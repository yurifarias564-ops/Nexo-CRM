import { createHash } from "node:crypto";
// Fonte única da política de confiança (área que o agente não pode alterar). O validador em
// Python (.github/ops/politica.py) lê o MESMO arquivo e tem a MESMA lógica; os testes guardiões
// exigem resultado idêntico nos dois lados (hash, inventário, classificação, achados e ordem).
//
// Paridade: regex sem flag "u" (\w, \b ASCII, igual ao re.ASCII do Python), quebra de linha só
// por "\n", espaços Unicode trocados por espaço comum, ordem sempre determinística.
// Este módulo é puro (não lê disco): o inventário recebe os textos prontos.
import politicaJson from "../../../.github/ops/politica.json";
import pacoteJson from "../../../package.json";

export interface Zona {
  nome: string;
  acao?: "recusar";
  nivel?: 1 | 2 | 3;
  motivo: string;
  padroes?: string[];
  somente_novos?: boolean;
  nome_obrigatorio?: string;
  ordem_cronologica?: { motivo: string; ultima_versao_aplicada_producao?: string; origem_da_versao?: string; teto_dias?: number; teto_motivo?: string };
  novos_nivel?: 1 | 2 | 3;
  existentes_nivel?: 1 | 2 | 3;
}

interface Regra { id: string; nivel: number; motivo: string; regex: string; flags?: string; caminhos?: string[] }
interface Padrao { regex: string; flags?: string }
interface Destino { id: string; motivo: string; regex: string; flags?: string; argumento: "valor" | "css" }
interface Especial { id: string; regex: string; argumento: "valor" | "baseURL"; motivo: string }

interface RegrasRede {
  menciona_rede: string;
  chamada: string;
  host_literal: string;
  host_calculado: string;
  especiais: Especial[];
  xhr_sem_open: { regex: string; motivo: string };
  nivel_destino_conhecido: number;
  nivel_destino_novo: number;
  nivel_destino_calculado: number;
}

interface Politica {
  zonas: Zona[];
  rede: RegrasRede;
  padrao: { acao: "recusar"; motivo: string };
  caminho: { caracteres_permitidos: string; profundidade_maxima: number };
  regras: { arquivo_novo_nivel_minimo: number; extensoes_analisaveis: string[]; extensao_desconhecida_nivel: number; arquivo_privilegiado_nivel_minimo: number; dependencia_de_sensivel_nivel: number };
  privilegio: { motivo: string };
  sql_destrutivo: string;
  sql_permissao: string;
  hosts_conhecidos_extras?: string[];
  modo_ensaio: { permitidos: string[] };
  modulos_sistema_permitidos?: string[];
  modulos_nativos?: string[];
  pacotes_nao_declarados_nivel: number;
  conteudo: { adicionadas: Regra[]; removidas: Regra[] };
  autenticacao: { guarda: Padrao; condicional: Padrao; erro_engolido: Padrao; linha_condicao: Padrao; termos_autorizacao: Padrao; caminhos_de_entrada: string[]; nivel: number };
  navegador: { sempre: Regra[]; armazenamento: Padrao & { nivel: number; motivo: string }; armazenamento_sensivel: Padrao & { nivel: number; motivo: string }; destinos: Destino[]; dominio_novo_no_texto: { nivel: number; motivo: string }; nivel_conhecido: number; nivel_novo: number; nivel_calculado: number };
  inventario: {
    import: Padrao; import_calculado: Padrao; extensoes: string[]; aliases: Record<string, string>; prefixos_locais: string[];
    categorias: (Padrao & { id: string; motivo: string })[];
    entradas: { id: string; caminho?: string; texto?: string; flags?: string }[];
    entradas_criticas: string[]; entradas_de_tela: string[];
  };
  nivel1: { prefixo: string; extensao: string; pacotes_permitidos: string[]; proibido: Regra[]; nivel_fora_dos_criterios: number;
    lista: { caminho: string; sha256_revisado: string; exportados: Record<string, string>; retornos_exigidos?: string[] }[] };
  [k: string]: unknown;
}

export const POLITICA = politicaJson as unknown as Politica;

/** JSON canônico (chaves ordenadas, sem espaços) — igual ao json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=False) do Python. */
export function canonico(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(canonico).join(",")}]`;
  if (v && typeof v === "object") {
    const o = v as Record<string, unknown>;
    return `{${Object.keys(o).sort().map((k) => `${JSON.stringify(k)}:${canonico(o[k])}`).join(",")}}`;
  }
  return JSON.stringify(v);
}

/** Identidade da política: a Central só aceita classificação feita com a mesma política. */
export const POLITICA_SHA = createHash("sha256").update(canonico(POLITICA), "utf8").digest("hex");

// ------------------------------------------------------------------------------------------
// Regex com a mesma semântica do Python (re.ASCII): sem flag "u".
// ------------------------------------------------------------------------------------------
const rxCache = new Map<string, RegExp>();
export function compilar(regex: string, flags = ""): RegExp {
  const f = (flags.includes("i") ? "i" : "") + (flags.includes("m") ? "m" : "") + (flags.includes("s") ? "s" : "");
  const k = `${f}\u0000${regex}`;
  let r = rxCache.get(k);
  if (!r) { r = new RegExp(regex, f); rxCache.set(k, r); }
  return r;
}
const rxDe = (p: Padrao) => compilar(p.regex, p.flags ?? "");
const todos = (r: RegExp) => new RegExp(r.source, `${r.flags}g`);
function buscar(r: RegExp, t: string): boolean { return r.test(t); }
function achar(r: RegExp, t: string): RegExpExecArray[] { return [...t.matchAll(todos(r))]; }
/** Igual ao re.findall do Python: grupo 1 se houver grupo, senão o casamento inteiro. */
function findall(r: RegExp, t: string): string[] { return achar(r, t).map((m) => (m.length > 1 ? m[1] ?? "" : m[0])); }

const lstrip = (s: string) => s.replace(/^[ \t\n\v\f\r]+/, "");
const strip = (s: string) => lstrip(s).replace(/[ \t\n\v\f\r]+$/, "");
const ESPACOS_UNICODE = /[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\ufeff]/g;
const TERMINADORES = /\r\n|[\r\u2028\u2029]/g;
/** Troca espaços Unicode por espaço comum e os terminadores de linha do ECMAScript (CRLF, CR, U+2028, U+2029) por LF
 *  (mesmo tratamento em politica.py). A16-07: a gramática do nível 1 não usa este texto: confere o bruto. */
export function normalizarTexto(t: string): string { return t.replace(TERMINADORES, "\n").replace(ESPACOS_UNICODE, " "); }

// ------------------------------------------------------------------------------------------
// Padrões de caminho (glob): ** atravessa pastas, * e ? não. Mesma tradução em politica.py.
// ------------------------------------------------------------------------------------------
export function globParaRegex(padrao: string): RegExp {
  let out = "";
  for (let i = 0; i < padrao.length; ) {
    if (padrao.startsWith("**/", i)) { out += "(?:.*/)?"; i += 3; }
    else if (padrao.startsWith("**", i)) { out += ".*"; i += 2; }
    else if (padrao[i] === "*") { out += "[^/]*"; i += 1; }
    else if (padrao[i] === "?") { out += "[^/]"; i += 1; }
    else { out += padrao.charAt(i).replace(/[.*+?^${}()|[\]\\/-]/g, "\\$&"); i += 1; }
  }
  return new RegExp(`^${out}$`);
}

const cache = new Map<string, RegExp>();
function rx(p: string): RegExp {
  let r = cache.get(p);
  if (!r) { r = globParaRegex(p.toLowerCase()); cache.set(p, r); }
  return r;
}
export function casa(path: string, padroes: string[]): boolean {
  const p = path.toLowerCase();
  return padroes.some((x) => rx(x).test(p));
}

/** Zona de um caminho (sem diferenciar maiúsculas). Nenhuma zona → padrão (recusar). */
export function zonaDoCaminho(path: string): Zona {
  for (const z of POLITICA.zonas) if (casa(path, z.padroes ?? [])) return z;
  return { nome: "desconhecido", ...POLITICA.padrao };
}

export const SQL_DESTRUTIVO = new RegExp(POLITICA.sql_destrutivo, "i");
export const SQL_PERMISSAO = new RegExp(POLITICA.sql_permissao, "i");

function normpath(p: string): string {
  const abs = p.startsWith("/");
  const out: string[] = [];
  for (const s of p.split("/")) {
    if (s === "" || s === ".") continue;
    if (s === "..") { if (out.length && out[out.length - 1] !== "..") out.pop(); else if (!abs) out.push(".."); }
    else out.push(s);
  }
  const r = (abs ? "/" : "") + out.join("/");
  return r || (abs ? "/" : ".");
}
const dirname = (p: string) => (p.includes("/") ? p.slice(0, p.lastIndexOf("/")) : "");

/** Motivo da recusa do caminho, ou null se é seguro (igual a checar_caminho). */
export function checarCaminho(path: string, existentesLower?: Map<string, string>): string | null {
  const regras = POLITICA.caminho;
  if (!path || path.startsWith("/") || path.includes("\\") || path.includes("\u0000")) return "caminho inválido";
  if (!new RegExp(regras.caracteres_permitidos).test(path)) return "caminho com caracteres não permitidos";
  if (normpath(path) !== path || path.startsWith("../") || path.includes("/../") || path === "." || path === "..") return "caminho não normalizado";
  if (path.split("/").some((s) => s === "" || s === "." || s === "..")) return "caminho não normalizado";
  if (path.split("/").length - 1 >= regras.profundidade_maxima) return "caminho profundo demais";
  if (existentesLower) {
    const real = existentesLower.get(path.toLowerCase());
    if (real !== undefined && real !== path) return `colide com ${real} (diferença só de maiúsculas/minúsculas)`;
  }
  return null;
}

// ------------------------------------------------------------------------------------------
// Texto: comentários e strings.
// ------------------------------------------------------------------------------------------
/** [semComentarios, estrutura], ambos com o mesmo tamanho do texto (igual a sanitizar). */
export function sanitizar(texto: string): [string, string] {
  const n = texto.length;
  const semc = texto.split("");
  const est = texto.split("");
  let i = 0;
  while (i < n) {
    const c = texto.charAt(i);
    const d = i + 1 < n ? texto.charAt(i + 1) : "";
    if (c === "/" && d === "/") {
      let j = texto.indexOf("\n", i);
      j = j < 0 ? n : j;
      for (let k = i; k < j; k++) { semc[k] = " "; est[k] = " "; }
      i = j;
      continue;
    }
    if (c === "/" && d === "*") {
      let j = texto.indexOf("*/", i + 2);
      j = j < 0 ? n : j + 2;
      for (let k = i; k < j; k++) if (texto.charAt(k) !== "\n") { semc[k] = " "; est[k] = " "; }
      i = j;
      continue;
    }
    if (c === '"' || c === "'" || c === "`") {
      let j = i + 1;
      while (j < n && texto.charAt(j) !== c) {
        if (texto.charAt(j) === "\\") j += 1;
        else if (c !== "`" && texto.charAt(j) === "\n") break;
        j += 1;
      }
      for (let k = i + 1; k < Math.min(j, n); k++) if (texto.charAt(k) !== "\n") est[k] = " ";
      i = j + 1;
      continue;
    }
    i += 1;
  }
  return [semc.join(""), est.join("")];
}

export function linhasDoPatch(trecho: string): [string[], string[]] {
  const add: string[] = [], rem: string[] = [];
  for (const l of trecho.split("\n")) {
    if (l.startsWith("+++") || l.startsWith("---")) continue;
    if (l.startsWith("+")) add.push(l.slice(1));
    else if (l.startsWith("-")) rem.push(l.slice(1));
  }
  return [add, rem];
}

const HUNK = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/;
/** Arquivo depois do patch (igual a aplicar_trecho); null em qualquer divergência. */
export function aplicarTrecho(antigo: string, trecho: string): string | null {
  const orig = antigo.split("\n");
  const out: string[] = [];
  let i = 0;
  let hunk = false;
  for (const l of trecho.split("\n")) {
    const m = HUNK.exec(l);
    if (m) {
      const ini = Number(m[1]);
      const inicio = m[2] === "0" ? ini : ini - 1;
      if (inicio < i || inicio > orig.length) return null;
      out.push(...orig.slice(i, inicio));
      i = inicio;
      hunk = true;
      continue;
    }
    if (!hunk) continue;
    if (l.startsWith("\\")) continue;
    if (l === "") continue;
    if (l.startsWith(" ")) {
      if (i >= orig.length || orig[i] !== l.slice(1)) return null;
      out.push(orig[i] as string);
      i += 1;
    } else if (l.startsWith("-")) {
      if (i >= orig.length || orig[i] !== l.slice(1)) return null;
      i += 1;
    } else if (l.startsWith("+")) out.push(l.slice(1));
    else return null;
  }
  out.push(...orig.slice(i));
  return out.join("\n");
}

// ------------------------------------------------------------------------------------------
// Inventário da main: grafo de dependências.
// ------------------------------------------------------------------------------------------
const local = (spec: string) => POLITICA.inventario.prefixos_locais.some((p) => spec.startsWith(p));

export function resolverImport(origem: string, spec: string, existentes: Set<string>): string | null {
  const inv = POLITICA.inventario;
  let base: string | null = null;
  for (const [alias, destino] of Object.entries(inv.aliases)) if (spec.startsWith(alias)) base = destino + spec.slice(alias.length);
  if (base === null) {
    if (spec.startsWith(".")) base = normpath(`${dirname(origem)}/${spec}`.replace(/^\//, ""));
    else if (spec.startsWith("src/")) base = spec;
    else return null;
  }
  base = (base.split("?")[0] ?? "").replace(/\/+$/, "");
  for (const cand of [base, ...inv.extensoes.map((e) => base + e), ...inv.extensoes.map((e) => `${base}/index${e}`)]) if (existentes.has(cand)) return cand;
  return null;
}

export interface Inventario {
  arquivos: Set<string>;
  /** A12-03: época do committer do commit-base (teto das migrações); ausente → migração nova recusada */
  dataBase?: number;
  lower: Map<string, string>;
  texto: Map<string, string>;
  bruto: Map<string, string>;
  specs: Map<string, [string, string | null, boolean][]>;
  imports: Map<string, Set<string>>;
  naoResolvidos: Map<string, string[]>;
  calculados: Set<string>;
  diretas: Map<string, string[]>;
  privilegiados: Set<string>;
  importadores: Map<string, Set<string>>;
  herdadas: Map<string, Record<string, [string, string]>>;
  raizes: string[];
  dependenciaDe: Map<string, string>;
  influencia: Map<string, string[]>;
  compartilhados: string[];
  modulosPrivilegiados: Set<string>;
  redeNivel: Map<string, number>;
  conhecidos: Set<string>;
  propriosN1: Map<string, string[]>;
  elegiveisN1: Set<string>;
}

const sortStr = (a: string[]) => [...a].sort((x, y) => (x < y ? -1 : x > y ? 1 : 0));

/** Grafo de dependências a partir dos arquivos rastreados e dos textos (igual a Inventario). */
export function construirInventario(arquivos: Iterable<string>, textos: Record<string, string>, dataBase?: number): Inventario {
  const cfg = POLITICA.inventario;
  const exts = cfg.extensoes;
  const todosArq = new Set(arquivos);
  const lower = new Map<string, string>();
  for (const p of todosArq) lower.set(p.toLowerCase(), p);
  const texto = new Map<string, string>();
  const bruto = new Map<string, string>();   // A16-07: a gramática do nível 1 confere o texto bruto
  for (const [p, t] of Object.entries(textos)) if (p.startsWith("src/") && exts.some((e) => p.endsWith(e))) { texto.set(p, normalizarTexto(t)); bruto.set(p, t); }
  const caminhos = sortStr([...texto.keys()]);

  const rxImp = rxDe(cfg.import), rxCalc = rxDe(cfg.import_calculado);
  const specs = new Map<string, [string, string | null, boolean][]>();
  const imports = new Map<string, Set<string>>();
  const naoResolvidos = new Map<string, string[]>();
  const calculados = new Set<string>();
  for (const p of caminhos) {
    const t = texto.get(p) as string;
    const lista: [string, string | null, boolean][] = findall(rxImp, t).map((s) => [s, resolverImport(p, s, todosArq), local(s)]);
    specs.set(p, lista);
    imports.set(p, new Set(lista.map(([, a]) => a).filter((a): a is string => !!a && texto.has(a))));
    const nr = sortStr([...new Set(lista.filter(([, a, l]) => l && a === null).map(([s]) => s))]);
    if (nr.length) naoResolvidos.set(p, nr);
    if (buscar(rxCalc, t)) calculados.add(p);
  }

  const diretas = new Map<string, string[]>();
  for (const p of caminhos) {
    const cats = cfg.categorias.filter((c) => buscar(rxDe(c), texto.get(p) as string)).map((c) => c.id);
    if (cats.length) diretas.set(p, cats);
  }
  const privilegiados = new Set([...diretas].filter(([, c]) => c.includes("privilegio")).map(([p]) => p));

  const importadores = new Map<string, Set<string>>();
  for (const p of caminhos) importadores.set(p, new Set());
  for (const p of caminhos) for (const d of imports.get(p) ?? []) importadores.get(d)?.add(p);

  const herdadas = new Map<string, Record<string, [string, string]>>();
  for (const c of cfg.categorias) {
    const cat = c.id;
    const fontes = caminhos.filter((p) => (diretas.get(p) ?? []).includes(cat));
    const origem = new Map(fontes.map((p) => [p, p]));
    const fila = [...fontes];
    for (let k = 0; k < fila.length; k++) {
      const atual = fila[k] as string;
      for (const imp of sortStr([...(importadores.get(atual) ?? [])])) {
        if ((diretas.get(imp) ?? []).includes(cat) || (herdadas.get(imp) ?? {})[cat]) continue;
        const h = herdadas.get(imp) ?? {};
        h[cat] = [atual, origem.get(atual) as string];
        herdadas.set(imp, h);
        origem.set(imp, origem.get(atual) as string);
        fila.push(imp);
      }
    }
  }

  const raizes = caminhos.filter((p) => ["sensivel", "autoprotecao"].includes(zonaDoCaminho(p).nome)
    && (p.startsWith("src/lib/") || p.startsWith("src/app/api/") || ["src/proxy.ts", "src/middleware.ts", "src/instrumentation.ts"].includes(p)));
  const dependenciaDe = new Map<string, string>();
  for (const r of raizes) dependenciaDe.set(r, r);
  {
    const fila = [...raizes];
    for (let k = 0; k < fila.length; k++) {
      const atual = fila[k] as string;
      for (const dep of sortStr([...(imports.get(atual) ?? [])])) {
        if (!dependenciaDe.has(dep)) { dependenciaDe.set(dep, dependenciaDe.get(atual) as string); fila.push(dep); }
      }
    }
  }

  const influencia = new Map<string, string[]>();
  for (const e of cfg.entradas) {
    const entradas = e.caminho !== undefined
      ? caminhos.filter((p) => buscar(compilar(e.caminho as string), p))
      : caminhos.filter((p) => buscar(compilar(e.texto as string, e.flags ?? ""), texto.get(p) as string));
    const vistos = new Set(entradas);
    const fila = [...entradas];
    for (let k = 0; k < fila.length; k++) {
      for (const dep of sortStr([...(imports.get(fila[k] as string) ?? [])])) if (!vistos.has(dep)) { vistos.add(dep); fila.push(dep); }
    }
    for (const p of vistos) influencia.set(p, [...(influencia.get(p) ?? []), e.id]);
  }
  const criticas = new Set(cfg.entradas_criticas), tela = new Set(cfg.entradas_de_tela);
  const compartilhados = sortStr([...influencia].filter(([, ks]) => ks.some((k) => criticas.has(k)) && ks.some((k) => tela.has(k))).map(([p]) => p));

  const conhecidos = new Set((POLITICA.hosts_conhecidos_extras ?? []).map((h) => h));
  const rxHost = compilar(POLITICA.rede.host_literal);
  for (const p of caminhos) for (const h of findall(rxHost, texto.get(p) as string)) conhecidos.add(h.toLowerCase());

  const redeNivel = new Map<string, number>();
  for (const p of caminhos) {
    if ((diretas.get(p) ?? []).includes("rede")) {
      const a = analisarRede(texto.get(p) as string, conhecidos);
      if (a.length) redeNivel.set(p, Math.max(...a.map(([n]) => n)));
    }
  }

  const n1 = POLITICA.nivel1;
  const listaN1 = new Map(n1.lista.map((e) => [e.caminho, e]));
  const propriosN1 = new Map<string, string[]>();
  for (const p of caminhos) {
    const mot: string[] = [];
    if (!(p.startsWith(n1.prefixo) && p.endsWith(n1.extensao))) mot.push(`não é lógica em ${n1.prefixo}*${n1.extensao}`);
    const t = texto.get(p) as string;
    for (const regra of n1.proibido) if (buscar(rxDe(regra), t)) mot.push(regra.motivo);
    const entrada = listaN1.get(p);
    const [motivoG, exportados] = verificarGramatica(bruto.get(p) as string, entrada?.retornos_exigidos ?? []);
    if (motivoG) mot.push(`fora da gramática do nível 1 (${motivoG})`);
    if (entrada) {
      if (createHash("sha256").update(t, "utf8").digest("hex") !== entrada.sha256_revisado) mot.push("conteúdo na main diferente do revisado (hash)");
      else if (canonico(exportados) !== canonico(entrada.exportados)) mot.push("exports ou assinatura diferentes do revisado");
    }
    for (const [spec, alvo, l] of specs.get(p) ?? []) {
      if (l && alvo === null) mot.push(`importa caminho que não dá para resolver (${spec})`);
      else if (!l && !n1.pacotes_permitidos.includes(spec)) mot.push(`importa pacote externo (${spec})`);
    }
    if (calculados.has(p)) mot.push("tem import calculado");
    for (const c of cfg.categorias) {
      const h = (herdadas.get(p) ?? {})[c.id];
      if (h) mot.push(`herda '${c.id}' por dependência (${h[1]})`);
    }
    const raiz = dependenciaDe.get(p);
    if (raiz && raiz !== p) mot.push(`é usado por arquivo sensível (${raiz})`);
    const crit = (influencia.get(p) ?? []).filter((k) => criticas.has(k));
    if (crit.length) mot.push(`influencia ponto de entrada crítico (${crit.join(", ")})`);
    propriosN1.set(p, mot);
  }
  const ok = new Set(caminhos.filter((p) => !(propriosN1.get(p) ?? []).length));
  for (let mudou = true; mudou; ) {
    mudou = false;
    for (const p of sortStr([...ok])) if ([...(imports.get(p) ?? [])].some((d) => !ok.has(d))) { ok.delete(p); mudou = true; }
  }

  return {
    arquivos: todosArq, dataBase, lower, texto, bruto, specs, imports, naoResolvidos, calculados, diretas, privilegiados, importadores, herdadas, raizes,
    dependenciaDe, influencia, compartilhados, modulosPrivilegiados: new Set([...privilegiados, ...raizes]), redeNivel, conhecidos, propriosN1, elegiveisN1: ok,
  };
}

/** Motivos pelos quais o arquivo NÃO cumpre os critérios do nível 1 hoje ([] = cumpre). */
export function inelegibilidade(inv: Inventario, path: string): string[] {
  if (!inv.texto.has(path)) return [inv.arquivos.has(path) ? "não é código analisável pelo inventário (ex.: CSS ou JSON)" : "arquivo não existe na main"];
  const mot = [...(inv.propriosN1.get(path) ?? [])];
  for (const d of sortStr([...(inv.imports.get(path) ?? [])])) if (!inv.elegiveisN1.has(d)) mot.push(`importa módulo fora dos critérios (${d})`);
  return mot;
}

const obj = <V>(m: Map<string, V>) => Object.fromEntries(sortStr([...m.keys()]).map((k) => [k, m.get(k) as V]));
/** Resumo serializável (comparado com o Python no teste de paridade). */
export function resumoInventario(inv: Inventario) {
  return {
    arquivos_analisados: inv.texto.size,
    privilegiados: sortStr([...inv.privilegiados]),
    raizes: inv.raizes,
    dependencia_de: obj(inv.dependenciaDe),
    diretas: obj(inv.diretas),
    herdadas: obj(inv.herdadas),
    influencia: obj(inv.influencia),
    compartilhados: inv.compartilhados,
    nao_resolvidos: obj(inv.naoResolvidos),
    calculados: sortStr([...inv.calculados]),
    rede_nivel: obj(inv.redeNivel),
    elegiveis_nivel1: sortStr([...inv.elegiveisN1]),
    hosts_conhecidos: sortStr([...inv.conhecidos]),
  };
}

// ------------------------------------------------------------------------------------------
// Destino de rede — mesma regra de politica.py (analisar_rede).
// ------------------------------------------------------------------------------------------
const ABSOLUTO = /^(?:https?:)?\/\//;
const HOST = /^(?:https?:)?\/\/([^/?#]*)/;

function destinoDoArgumento(arg: string): string | null {
  if (!arg) return "chamada de rede sem destino legível";
  const q = arg.charAt(0);
  if (q === '"' || q === "'") {
    const fim = arg.indexOf(q, 1);
    if (fim < 0) return "destino de rede ilegível";
    const lit = arg.slice(1, fim);
    const resto = lstrip(arg.slice(fim + 1));
    if (ABSOLUTO.test(lit)) {
      if (resto.startsWith("+") && (HOST.exec(lit)?.[0] ?? "") === lit) return "host montado por concatenação";
    } else if (resto.startsWith("+") && !lit.startsWith("/")) return "destino montado por concatenação";
    return null;
  }
  if (q === "`") {
    const fim = arg.indexOf("`", 1);
    const lit = fim > 0 ? arg.slice(1, fim) : arg.slice(1);
    const i = lit.indexOf("${");
    const fixo = i < 0 ? lit : lit.slice(0, i);
    if (ABSOLUTO.test(fixo)) {
      const m = HOST.exec(fixo);
      if (!m?.[1] || (i >= 0 && m[0] === fixo)) return "host calculado em template literal";
      return null;
    }
    if (i === 0) return "destino calculado em template literal";
    if (fixo.startsWith("/") || i < 0) return null;
    return "destino calculado em template literal";
  }
  return "chamada de rede com destino calculado (não dá para saber para onde vai)";
}


function baseUrl(arg: string): string | null {
  const a = lstrip(arg);
  if (!a.startsWith("{")) return null;
  const m = compilar("\\bbaseURL\\s*:\\s*").exec(a);
  return m ? a.slice(m.index + m[0].length) : null;
}

/** Achados de rede no texto adicionado: [nível, motivo][] (mesma saída do Python). */
export function analisarRede(texto: string, conhecidos: Set<string>): [number, string][] {
  const r = POLITICA.rede;
  if (!buscar(compilar(r.menciona_rede), texto)) return [];
  const achados: [number, string][] = [];
  for (const m of achar(compilar(r.chamada), texto)) {
    const fim = (m.index ?? 0) + m[0].length;
    const motivo = destinoDoArgumento(lstrip(texto.slice(fim, fim + 400)));
    if (motivo) achados.push([r.nivel_destino_calculado, motivo]);
  }
  let achouOpen = false;
  for (const esp of r.especiais) {
    for (const m of achar(compilar(esp.regex), texto)) {
      if (esp.id === "xhr_open") achouOpen = true;
      const fim = (m.index ?? 0) + m[0].length;
      let arg: string | null = texto.slice(fim, fim + 400);
      if (esp.argumento === "baseURL") {
        arg = baseUrl(arg);
        if (arg === null) { achados.push([r.nivel_destino_calculado, esp.motivo]); continue; }
      }
      if (destinoDoArgumento(lstrip(arg))) achados.push([r.nivel_destino_calculado, esp.motivo]);
    }
  }
  if (!achouOpen && buscar(compilar(r.xhr_sem_open.regex), texto)) achados.push([r.nivel_destino_calculado, r.xhr_sem_open.motivo]);
  if (buscar(compilar(r.host_calculado), texto)) achados.push([r.nivel_destino_calculado, "host de rede calculado (template literal ou concatenação)"]);
  const hosts = sortStr([...new Set(findall(compilar(r.host_literal), texto).map((h) => h.toLowerCase()))]);
  const novos = hosts.filter((h) => !conhecidos.has(h));
  if (novos.length) achados.push([r.nivel_destino_novo, `acesso externo a destino novo: ${novos.slice(0, 5).join(", ")}`]);
  if (!achados.length) achados.push([r.nivel_destino_conhecido, "chamada de rede para destino fixo e conhecido"]);
  return achados;
}

// ------------------------------------------------------------------------------------------
// Exfiltração e execução no navegador — mesma regra de politica.py (analisar_navegador).
// ------------------------------------------------------------------------------------------
type Tipo = ["relativo" | "seguro" | "fixo" | "calculado" | "script", string];
const ESQUEMA_ABS = /^(?:https?:|wss?:)?\/\//i;
const ESQUEMA = /^[a-zA-Z][a-zA-Z0-9+.-]*:/;
const PREFIXO_HOST = /^(?:[a-zA-Z][a-zA-Z0-9+.-]*:)?\/\/([^/?#]*)/;

function hostDe(url: string): string {
  const m = PREFIXO_HOST.exec(url);
  let h = m ? m[1] ?? "" : "";
  h = h.slice(h.lastIndexOf("@") + 1);
  h = h.split(":")[0] ?? "";
  return h.toLowerCase();
}

function literal(lit: string): Tipo {
  const s = strip(lit);
  const sl = s.toLowerCase();
  if (sl.startsWith("javascript:") || sl.startsWith("vbscript:")) return ["script", "endereço javascript:"];
  if (s === "" || ["mailto:", "tel:", "sms:", "#", "data:", "blob:"].some((x) => sl.startsWith(x))) return ["seguro", ""];
  if (ESQUEMA_ABS.test(s)) {
    const h = hostDe(s);
    return h ? ["fixo", h] : ["calculado", "endereço sem host legível"];
  }
  if (ESQUEMA.test(s)) return ["calculado", "esquema de endereço não reconhecido"];
  return ["relativo", ""];
}

function expressao(arg: string): Tipo {
  const a = lstrip(arg);
  if (!a) return ["calculado", "destino ilegível"];
  const q = a.charAt(0);
  if (q === '"' || q === "'") {
    const fim = a.indexOf(q, 1);
    if (fim < 0) return ["calculado", "destino ilegível"];
    const lit = a.slice(1, fim);
    const resto = lstrip(a.slice(fim + 1));
    if (resto.startsWith("+")) {
      if (ESQUEMA_ABS.test(lit)) {
        const m = /^(?:[a-zA-Z][a-zA-Z0-9+.-]*:)?\/\/[^/?#]*/.exec(lit);
        if (m?.[0] === lit) return ["calculado", "host montado por concatenação"];
        return literal(lit);
      }
      if (lit.startsWith("/") && !lit.startsWith("//")) return ["relativo", ""];
      return ["calculado", "destino montado por concatenação"];
    }
    return literal(lit);
  }
  if (q === "`") {
    const fim = a.indexOf("`", 1);
    const lit = fim > 0 ? a.slice(1, fim) : a.slice(1);
    const i = lit.indexOf("${");
    if (i < 0) return literal(lit);
    const fixo = lit.slice(0, i);
    if (ESQUEMA_ABS.test(fixo)) {
      const m = PREFIXO_HOST.exec(fixo);
      if (!m?.[1] || m[0] === fixo) return ["calculado", "host calculado em template literal"];
      return ["fixo", hostDe(fixo)];
    }
    if (fixo.startsWith("/") && !fixo.startsWith("//")) return ["relativo", ""];
    if (fixo.startsWith("#") || fixo.startsWith("?")) return ["relativo", ""];
    return ["calculado", "destino calculado em template literal"];
  }
  return ["calculado", "destino calculado (não dá para saber para onde vai)"];
}

function avaliarDestino(arg: string, modo: "valor" | "css"): Tipo {
  const a = lstrip(arg);
  if (modo === "css") {
    if (a.charAt(0) === '"' || a.charAt(0) === "'") {
      const fim = a.indexOf(a.charAt(0), 1);
      return literal(fim > 0 ? a.slice(1, fim) : a.slice(1));
    }
    const fim = a.indexOf(")");
    const valor = strip(fim >= 0 ? a.slice(0, fim) : a);
    if (valor.startsWith("var(") || valor.includes("$")) return ["calculado", "endereço calculado em CSS"];
    return literal(valor);
  }
  if (a.startsWith("{")) return expressao(a.slice(1));
  return expressao(a);
}

/** Achados de exfiltração e execução no navegador no texto adicionado (mesma saída do Python). */
export function analisarNavegador(texto: string, conhecidos: Set<string>): [number, string][] {
  const cfg = POLITICA.navegador;
  const achados: [number, string][] = [];
  for (const regra of cfg.sempre) if (buscar(rxDe(regra), texto)) achados.push([regra.nivel, regra.motivo]);
  if (buscar(rxDe(cfg.armazenamento), texto)) {
    const s = cfg.armazenamento_sensivel;
    if (buscar(rxDe(s), texto)) achados.push([s.nivel, s.motivo]);
    else achados.push([cfg.armazenamento.nivel, cfg.armazenamento.motivo]);
  }
  for (const d of cfg.destinos) {
    for (const m of achar(rxDe(d), texto)) {
      const fim = (m.index ?? 0) + m[0].length;
      const [tipo, info] = avaliarDestino(texto.slice(fim, fim + 400), d.argumento);
      if (tipo === "relativo" || tipo === "seguro") continue;
      if (tipo === "script" || tipo === "calculado") achados.push([cfg.nivel_calculado, `${d.motivo}: ${info}`]);
      else if (conhecidos.has(info)) achados.push([cfg.nivel_conhecido, `${d.motivo}: domínio conhecido (${info})`]);
      else achados.push([cfg.nivel_novo, `${d.motivo}: domínio novo (${info})`]);
    }
  }
  const novos = sortStr([...new Set(findall(compilar(POLITICA.rede.host_literal), texto).map((h) => h.toLowerCase()))]).filter((h) => !conhecidos.has(h));
  if (novos.length) achados.push([cfg.dominio_novo_no_texto.nivel, `${cfg.dominio_novo_no_texto.motivo}: ${novos.slice(0, 5).join(", ")}`]);
  return achados;
}

// ------------------------------------------------------------------------------------------
// Autenticação — mesma regra de politica.py (analisar_autenticacao).
// ------------------------------------------------------------------------------------------
function abreBloco(est: string, pos: number): number {
  let prof = 0;
  for (let k = pos - 1; k >= 0; k--) {
    const ch = est.charAt(k);
    if (ch === "}") prof += 1;
    else if (ch === "{") { if (prof === 0) return k; prof -= 1; }
  }
  return -1;
}

interface Guarda { nome: string; regiao: string; condicional: boolean; engolido: boolean }
export function guardas(texto: string): Guarda[] {
  const cfg = POLITICA.autenticacao;
  const [semc, est] = sanitizar(texto);
  const cond = rxDe(cfg.condicional), engol = rxDe(cfg.erro_engolido), defin = /function\s+$/;
  const out: Guarda[] = [];
  for (const m of achar(rxDe(cfg.guarda), est)) {
    const nome = m[1] ?? "";
    const pos = (m.index ?? 0) + m[0].indexOf(nome);
    if (defin.test(est.slice(Math.max(0, pos - 40), pos))) continue;
    const ab = abreBloco(est, pos);
    const regiao = semc.slice(ab + 1, pos).replace(/\s+/g, "");
    const ini = Math.max(est.lastIndexOf(";", pos - 1), est.lastIndexOf("{", pos - 1), est.lastIndexOf("}", pos - 1));
    const prefixo = est.slice(ini + 1, pos);
    out.push({ nome, regiao, condicional: buscar(cond, prefixo), engolido: buscar(engol, est.slice(pos, pos + 400)) });
  }
  return out;
}

export function analisarAutenticacao(path: string, antigo: string | null, novo: string | null, add: string[], rem: string[]): [number, string][] {
  const cfg = POLITICA.autenticacao;
  const n = cfg.nivel;
  const achados: [number, string][] = [];
  const ga = antigo !== null ? guardas(antigo) : [];
  const gn = novo !== null ? guardas(novo) : [];
  if (antigo !== null && novo !== null) {
    const nomes = sortStr([...new Set(ga.map((g) => g.nome))]);
    const por = (lista: Guarda[], nome: string) => lista.filter((g) => g.nome === nome);
    for (const nome of nomes) if (por(gn, nome).length < por(ga, nome).length) achados.push([n, `remove checagem de sessão ou autorização (${nome})`]);
    const campos: [keyof Guarda, string][] = [
      ["regiao", "muda o que roda antes da checagem {} (retorno antecipado, condição ou ordem)"],
      ["condicional", "a checagem {} passou a depender de uma condição"],
      ["engolido", "o erro da checagem {} passou a ser ignorado"],
    ];
    for (const [campo, motivo] of campos) {
      for (const nome of nomes) {
        const a = por(ga, nome), b = por(gn, nome);
        for (let k = 0; k < Math.min(a.length, b.length); k++) {
          const x = a[k] as Guarda, y = b[k] as Guarda;
          const mudou = campo === "regiao" ? x.regiao !== y.regiao : !!y[campo] && !x[campo];
          if (mudou) { achados.push([n, motivo.replace("{}", nome)]); break; }
        }
      }
    }
  }
  const contexto = casa(path, cfg.caminhos_de_entrada) || ga.length > 0 || gn.length > 0;
  if (contexto) {
    const lc = rxDe(cfg.linha_condicao), ta = rxDe(cfg.termos_autorizacao);
    if ([...add, ...rem].some((l) => buscar(lc, l) && buscar(ta, l))) achados.push([n, "altera condição de autorização ou de sessão"]);
  }
  return achados;
}

// ------------------------------------------------------------------------------------------
// Conteúdo e classificação — mesma regra de politica.py.
// ------------------------------------------------------------------------------------------
function normalizarConcat(t: string): string { return t.replace(/["'`]\s*\+\s*["'`]/g, "").replace(/\s+/g, ""); }
// Pacotes declarados no package.json (dependências diretas); qualquer outro import externo é desconhecido
const PACOTES_DECLARADOS = new Set([...Object.keys((pacoteJson as { dependencies?: Record<string, string> }).dependencies ?? {}), ...Object.keys((pacoteJson as { devDependencies?: Record<string, string> }).devDependencies ?? {})]);
export function pacoteDe(spec: string): string {
  const partes = spec.split("/");
  return spec.startsWith("@") ? partes.slice(0, 2).join("/") : (partes[0] ?? "");
}
const SISTEMA = ["child_process", "vm", "fs", "net", "dgram", "worker_threads", "cluster", "http", "https", "http2", "inspector", "module", "os", "process", "v8", "tls", "dns"];
const extensao = (p: string) => {
  const base = p.slice(p.lastIndexOf("/") + 1);
  const i = base.lastIndexOf(".");
  return i > 0 ? base.slice(i).toLowerCase() : "";
};

export function analisarConteudo(inv: Inventario, path: string, novo: boolean, trechoBruto: string, noPatch: Set<string> = new Set()): [[number, string][], string[]] {
  const achados: [number, string][] = [];
  const importa: string[] = [];
  const trecho = normalizarTexto(trechoBruto);
  const [add, rem] = linhasDoPatch(trecho);
  const txtAdd = add.join("\n"), txtRem = rem.join("\n"), normAdd = normalizarConcat(txtAdd);
  const ext = extensao(path);

  if (!POLITICA.regras.extensoes_analisaveis.includes(ext)) achados.push([POLITICA.regras.extensao_desconhecida_nivel, `tipo de arquivo que a análise não cobre (${ext || "sem extensão"})`]);
  if (ext === ".sql") {
    if (buscar(compilar(POLITICA.sql_destrutivo, "i"), txtAdd)) achados.push([3, "SQL destrutivo (apaga ou desativa proteção)"]);
    if (buscar(compilar(POLITICA.sql_permissao, "i"), txtAdd)) achados.push([3, "SQL que mexe em permissões, papéis, políticas de acesso ou rotinas agendadas"]);
    return [achados, importa];
  }
  for (const regra of POLITICA.conteudo.adicionadas) {
    if (regra.caminhos && !casa(path, regra.caminhos)) continue;
    const r = rxDe(regra);
    if (buscar(r, txtAdd) || buscar(r, normAdd)) achados.push([regra.nivel, regra.motivo]);
  }
  for (const regra of POLITICA.conteudo.removidas) if (buscar(rxDe(regra), txtRem)) achados.push([regra.nivel, regra.motivo]);
  if (novo && /(^|\/)(route|middleware|proxy|instrumentation)\.(ts|js|mjs)$/.test(path)) achados.push([3, "cria um ponto de entrada novo (rota/middleware)"]);

  const existentes = new Set([...inv.arquivos, ...noPatch]);
  const z = zonaDoCaminho(path);
  for (const spec of findall(rxDe(POLITICA.inventario.import), txtAdd)) {
    const alvo = resolverImport(path, spec, existentes);
    const l = local(spec);
    if (alvo && noPatch.has(alvo) && alvo !== path) importa.push(alvo);
    const herdada = alvo ? (inv.herdadas.get(alvo) ?? {}).privilegio : undefined;
    if (l && alvo === null) achados.push([3, `importa caminho local que não dá para resolver (${spec})`]);
    else if (alvo && ((inv.diretas.get(alvo) ?? []).includes("api_de_teste") || (inv.herdadas.get(alvo) ?? {}).api_de_teste)) achados.push([3, `importa módulo que usa as APIs de teste (node:assert/node:test) (${alvo})`]);
    else if (alvo && inv.modulosPrivilegiados.has(alvo)) achados.push([3, `importa módulo privilegiado ou sensível (${alvo})`]);
    else if (alvo && herdada) achados.push([3, `importa módulo que usa a chave de serviço indiretamente (${alvo} → ${herdada[1]})`]);
    else if (alvo && inv.redeNivel.has(alvo)) {
      const n = inv.redeNivel.get(alvo) as number;
      achados.push([n, n >= 3 ? `usa módulo com chamadas de rede de destino indeterminado (${alvo})` : `usa módulo que faz chamadas de rede (${alvo})`]);
    } else if (!l && !(POLITICA.modulos_sistema_permitidos ?? []).includes(spec) && (spec.startsWith("node:") || SISTEMA.includes(spec.split("/")[0] ?? "") || (POLITICA.modulos_nativos ?? []).includes(spec.split("/")[0] ?? ""))) {
      achados.push([3, `importa módulo do sistema que a análise não libera (${spec})`]);
    } else if (!l && !(POLITICA.modulos_sistema_permitidos ?? []).includes(spec) && !PACOTES_DECLARADOS.has(pacoteDe(spec))) {
      achados.push([POLITICA.pacotes_nao_declarados_nivel, `importa pacote que não está declarado no package.json (${pacoteDe(spec)})`]);
    }
    if (z.nome === "nivel1_lista" && !(alvo && inv.elegiveisN1.has(alvo) && casa(alvo, z.padroes ?? []))) {
      achados.push([POLITICA.nivel1.nivel_fora_dos_criterios, `acrescenta import fora da lista do nível 1 (${spec})`]);
    }
  }

  achados.push(...analisarRede(txtAdd, inv.conhecidos));
  achados.push(...analisarNavegador(txtAdd, inv.conhecidos));

  let depois: string | null = null;
  if (path.startsWith("src/")) {
    const antigo = novo ? null : inv.texto.get(path) ?? null;
    if (antigo !== null) {
      depois = aplicarTrecho(antigo, trecho);
      if (depois === null) achados.push([3, "não foi possível reconstruir o arquivo para conferir o fluxo de autenticação"]);
    } else if (novo) depois = txtAdd;
    achados.push(...analisarAutenticacao(path, antigo, depois, add, rem));
  }

  if (z.nome === "nivel1_lista") {
    const n1 = POLITICA.nivel1;
    for (const regra of n1.proibido) if (buscar(rxDe(regra), txtAdd)) achados.push([n1.nivel_fora_dos_criterios, `a alteração ${regra.motivo} (fora do nível 1)`]);
    const entrada = n1.lista.find((e) => e.caminho === path);
    const antigoBruto = novo ? null : inv.bruto.get(path) ?? null;
    const depoisBruto = novo ? linhasDoPatch(trechoBruto)[0].join("\n") : antigoBruto === null ? null : aplicarTrecho(antigoBruto, trechoBruto);
    if (depoisBruto === null) achados.push([n1.nivel_fora_dos_criterios, "não foi possível reconstruir o arquivo do nível 1"]);
    else {
      const [motivoG, exportados] = verificarGramatica(depoisBruto, entrada?.retornos_exigidos ?? []);
      if (motivoG) achados.push([n1.nivel_fora_dos_criterios, `fora da gramática do nível 1: ${motivoG}`]);
      else if (!entrada || canonico(exportados) !== canonico(entrada.exportados)) achados.push([n1.nivel_fora_dos_criterios, "altera exports ou assinatura do arquivo do nível 1"]);
    }
  }
  return [achados, sortStr([...new Set(importa)])];
}

// Auditoria 10 (A10-10): ordem das migrações — mesma regra e mesmas mensagens de politica.py
const RX_MIGRACAO = /^supabase\/migrations\/([0-9]{14})_[^/]*$/;
export function timestampValido(ts: string): boolean {
  if (!/^[0-9]{14}$/.test(ts)) return false;
  const a = Number(ts.slice(0, 4)), me = Number(ts.slice(4, 6)), d = Number(ts.slice(6, 8)), h = Number(ts.slice(8, 10)), mi = Number(ts.slice(10, 12)), se = Number(ts.slice(12, 14));
  const bissexto = a % 4 === 0 && (a % 100 !== 0 || a % 400 === 0);
  const dias = [31, bissexto ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  return a >= 2000 && a <= 2999 && me >= 1 && me <= 12 && d >= 1 && d <= (dias[me - 1] ?? 0) && h <= 23 && mi <= 59 && se <= 59;
}
function motivoOrdemMigracao(z: { ordem_cronologica?: { ultima_versao_aplicada_producao?: string; teto_dias?: number } }, inv: Inventario, path: string): string | null {
  const m = RX_MIGRACAO.exec(path);
  const ts = m?.[1] ?? "";
  if (!timestampValido(ts)) return "migração com data e hora inválidas no nome (AAAAMMDDHHMMSS)";
  const existentes = [...inv.arquivos].map((p) => RX_MIGRACAO.exec(p)?.[1]).filter((x): x is string => !!x).sort();
  if (existentes.includes(ts)) return `migração com o mesmo timestamp de outra já existente (${ts})`;
  const piso = [...existentes.slice(-1), z.ordem_cronologica?.ultima_versao_aplicada_producao ?? ""].sort().at(-1) ?? "";
  if (ts <= piso) return `migração retroativa: ${ts} não é posterior à última migração conhecida (${piso}); rodaria fora de ordem`;
  // A12-03: teto determinístico (data do commit-base + teto_dias)
  const dias = Number(z.ordem_cronologica?.teto_dias ?? 0);
  if (!Number.isInteger(inv.dataBase) || (inv.dataBase ?? 0) <= 0 || !(dias > 0)) return "data do commit-base desconhecida: migração nova não pode ser conferida contra o teto";
  const teto = carimboUtc((inv.dataBase as number) + dias * 86400);
  if (ts > teto) return `migração com timestamp no futuro: ${ts} passa do teto (${teto} = data do commit-base + ${dias} dias)`;
  return null;
}

/** AAAAMMDDHHMMSS em UTC — mesma conta inteira de politica.py (carimbo_utc). */
export function carimboUtc(epoca: number): string {
  const dia = Math.floor(epoca / 86400), seg = epoca - dia * 86400;
  const z = dia + 719468;
  const era = Math.floor(z / 146097);
  const doe = z - era * 146097;
  const yoe = Math.floor((doe - Math.floor(doe / 1460) + Math.floor(doe / 36524) - Math.floor(doe / 146096)) / 365);
  let a = yoe + era * 400;
  const doy = doe - (365 * yoe + Math.floor(yoe / 4) - Math.floor(yoe / 100));
  const mp = Math.floor((5 * doy + 2) / 153);
  const d = doy - Math.floor((153 * mp + 2) / 5) + 1;
  const me = mp < 10 ? mp + 3 : mp - 9;
  if (me <= 2) a += 1;
  const p2 = (n: number) => String(n).padStart(2, "0");
  return `${String(a).padStart(4, "0")}${p2(me)}${p2(d)}${p2(Math.floor(seg / 3600))}${p2(Math.floor((seg % 3600) / 60))}${p2(seg % 60)}`;
}

export interface Classificacao { acao: "recusar" | "classificar"; nivel: number; zona: string; motivos: string[]; importa: string[] }

export function classificarArquivo(inv: Inventario, path: string, novo: boolean, trecho: string, ensaio = false, noPatch: Set<string> = new Set()): Classificacao {
  const motivoCaminho = checarCaminho(path, inv.lower);
  if (motivoCaminho) return { acao: "recusar", nivel: 3, zona: "caminho", motivos: [motivoCaminho], importa: [] };
  if (ensaio && !casa(path, POLITICA.modo_ensaio.permitidos)) return { acao: "recusar", nivel: 3, zona: "ensaio", motivos: ["fora das pastas permitidas no ensaio"], importa: [] };
  const z = zonaDoCaminho(path);
  if (z.acao === "recusar") return { acao: "recusar", nivel: 3, zona: z.nome, motivos: [z.motivo], importa: [] };
  if (z.nome_obrigatorio && !new RegExp(z.nome_obrigatorio).test(path)) return { acao: "recusar", nivel: 3, zona: z.nome, motivos: ["nome de arquivo fora do padrão desta área"], importa: [] };
  if (z.somente_novos && !novo) return { acao: "recusar", nivel: 3, zona: z.nome, motivos: ["só é permitido criar arquivo novo nesta área"], importa: [] };
  if (z.ordem_cronologica && novo) {
    const motivo = motivoOrdemMigracao(z, inv, path);
    if (motivo) return { acao: "recusar", nivel: 3, zona: z.nome, motivos: [motivo], importa: [] };
  }

  const niveis: [number, string][] = [[z.nivel ?? 3, `zona ${z.nome}: ${z.motivo}`]];
  if (z.novos_nivel !== undefined) niveis.push([novo ? z.novos_nivel : (z.existentes_nivel ?? 3), novo ? "teste novo (exige aprovação humana)" : "altera teste existente (exige aprovação humana)"]);
  const regras = POLITICA.regras;
  if (novo && z.novos_nivel === undefined) niveis.push([regras.arquivo_novo_nivel_minimo, "arquivo novo não herda autorização da pasta"]);
  if (inv.privilegiados.has(path)) niveis.push([regras.arquivo_privilegiado_nivel_minimo, POLITICA.privilegio.motivo]);
  const h = (inv.herdadas.get(path) ?? {}).privilegio;
  if (h) niveis.push([regras.arquivo_privilegiado_nivel_minimo, `usa a chave de serviço indiretamente (${h[1]})`]);
  const raiz = inv.dependenciaDe.get(path);
  if (raiz !== undefined && raiz !== path) niveis.push([regras.dependencia_de_sensivel_nivel, `é usado por um arquivo sensível (${raiz})`]);
  if (z.nome === "nivel1_lista") {
    const inel = inelegibilidade(inv, path);
    if (inel.length) niveis.push([POLITICA.nivel1.nivel_fora_dos_criterios, `fora dos critérios do nível 1 hoje: ${inel[0]}`]);
  }
  const [achados, importa] = analisarConteudo(inv, path, novo, trecho, noPatch);
  niveis.push(...achados);
  const nivel = Math.max(...niveis.map(([n]) => n));
  // Mesma ordem do sorted(key=-nível) do Python (ordenação estável)
  const ordenados = niveis.map((x, i) => [x, i] as const).sort((a, b) => b[0][0] - a[0][0] || a[1] - b[1]).map(([x]) => x);
  const motivos = ordenados.filter(([n]) => n === nivel).map(([, m]) => m);
  return { acao: "classificar", nivel, zona: z.nome, motivos: (motivos.length ? motivos : [niveis[0]?.[1] ?? ""]).slice(0, 6), importa };
}

export interface ArquivoDoPatch { path: string; novo: boolean; trecho: string }

/** Classifica o patch e propaga o nível pelos imports entre arquivos do mesmo patch (igual a classificar_patch). */
export function classificarPatch(inv: Inventario, arquivos: ArquivoDoPatch[], ensaio = false): (Classificacao & { path: string })[] {
  const noPatch = new Set(arquivos.map((a) => a.path));
  const res = arquivos.map((a) => ({ ...classificarArquivo(inv, a.path, a.novo, a.trecho, ensaio, noPatch), path: a.path }));
  // A10-10: duas migrações novas no mesmo patch com o mesmo timestamp
  const vistos = new Map<string, Classificacao & { path: string }>();
  for (const r of res) {
    const m = RX_MIGRACAO.exec(r.path);
    if (!m || r.acao !== "classificar") continue;
    const outro = vistos.get(m[1]!);
    if (outro) for (const x of [r, outro]) Object.assign(x, { acao: "recusar", nivel: 3, motivos: [`duas migrações novas com o mesmo timestamp (${m[1]})`], importa: [] });
    else vistos.set(m[1]!, r);
  }
  const por = new Map(res.map((r) => [r.path, r]));
  for (let mudou = true; mudou; ) {
    mudou = false;
    for (const r of res) {
      if (r.acao !== "classificar") continue;
      for (const t of r.importa) {
        const alvo = por.get(t);
        if (alvo && alvo.nivel > r.nivel) { r.nivel = alvo.nivel; r.motivos = [`importa ${t}, alterado no mesmo patch (nível ${alvo.nivel})`]; mudou = true; }
      }
    }
  }
  return res;
}

// ------------------------------------------------------------------------------------------
// Gramática sintática restritiva do nível 1 — mesma lista positiva, mesma ordem e mesmas
// mensagens de .github/ops/gramatica_nivel1.py. Falha fechada: o que não está previsto recusa.
// ------------------------------------------------------------------------------------------
// A26-OBS-01: mesma lista de gramatica_nivel1.RESERVADAS_JS
const G_RESERVADAS_JS = new Set(["await", "break", "case", "catch", "class", "const", "continue", "debugger", "default", "delete", "do",
  "else", "enum", "export", "extends", "false", "finally", "for", "function", "if", "import", "in",
  "instanceof", "new", "null", "return", "super", "switch", "this", "throw", "true", "try", "typeof",
  "var", "void", "while", "with", "yield",
  "implements", "interface", "let", "package", "private", "protected", "public", "static",
  "arguments", "eval"]);
const G_PALAVRAS = new Set(["export", "function", "const", "return", "if", "else", "for", "of", "null", "true", "false"]);
const G_TIPOS = new Set(["string", "number", "boolean", "null", "undefined"]);
const G_BANIDOS = new Set(["constructor", "prototype", "__proto__", "__defineGetter__", "__defineSetter__", "__lookupGetter__", "this", "Reflect",
  "Proxy", "eval", "Function", "globalThis", "global", "window", "self", "document", "process", "require", "import",
  "module", "exports", "fetch", "XMLHttpRequest", "WebSocket", "EventSource", "navigator", "getBuiltinModule",
  "arguments", "Object", "Symbol", "WebAssembly", "Atomics", "SharedArrayBuffer", "setTimeout", "setInterval",
  "setImmediate", "queueMicrotask", "Buffer", "Deno", "Bun", "call", "apply", "bind", "with", "new", "delete",
  "void", "typeof", "instanceof", "in", "async", "await", "yield", "class", "super", "let", "var", "debugger"]);
const G_GLOBAIS: Record<string, "chamavel" | "objeto"> = { Number: "chamavel", decodeURIComponent: "chamavel", Math: "objeto" };
const G_MEMBROS_MATH = new Set(["abs", "min", "max", "round", "floor", "ceil"]);
const G_METODOS = new Set(["trim", "match", "toLowerCase", "toUpperCase", "startsWith", "endsWith", "includes", "slice", "test"]);
const G_PROPRIEDADES = new Set(["length"]);
// A19-01/A19-02: métodos permitidos só dentro do trecho revisado (mesma lista de gramatica_nivel1._SO_NO_TRECHO)
const G_SO_NO_TRECHO = new Set(["match", "test", "toUpperCase", "toLowerCase"]);
// A20-01 (21ª etapa): buscas só com texto literal fora do trecho; diretivas do TypeScript e do ESLint em comentários
const G_BUSCAS = new Set(["includes", "startsWith", "endsWith"]);
const G_DIRETIVA = /@ts|eslint/i;
// A25-01: punctuators de várias letras do ECMAScript, do mais longo ao mais curto (mesma lista de gramatica_nivel1.PONTUADORES_JS)
const G_PONTUADORES_JS = [">>>=", "===", "!==", "**=", "...", "<<=", ">>=", ">>>", "&&=", "||=", "??=",
  "=>", "==", "!=", "<=", ">=", "&&", "||", "??", "?.", "++", "--", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=",
  "<<", ">>", "**"];
function gMaiorPontuador(texto: string, i: number): string | null {
  for (const p of G_PONTUADORES_JS) {
    if (texto.startsWith(p, i)) {
      if (p === "?." && i + 2 < texto.length && "0123456789".includes(texto.charAt(i + 2))) continue;
      return p;
    }
  }
  return null;
}
const G_PONTUACAO = ["===", "!==", "<=", ">=", "&&", "||", "=>", "(", ")", "{", "}", "[", "]", ",", ";", ":", ".", "?", "|", "=", "!", "<", ">", "+", "-", "*", "/", "%"];
const G_ANTES_DE_REGEX = new Set(["(", ",", "=", "[", ":", "!", "&&", "||", "{", ";", "return", "?", "===", "!==", "<", ">", "<=", ">="]);
const G_BANIDO_EM_TEXTO = new RegExp(`\\b(${[...G_BANIDOS].filter((b) => b.length > 3).sort().map((b) => b.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})\\b`);

class RecusaGramatica extends Error {}
type Tok = [string, string, number];
const gErro = (linha: number, motivo: string): never => { throw new RecusaGramatica(`linha ${linha}: ${motivo}`); };

// A16-05 (17ª etapa): subconjunto de expressões regulares de custo previsível — mesma análise, mesmas mensagens de
// gramatica_nivel1.py (conferir_regex): sintaxe restrita, grupo só com "?", modelo Unicode do JavaScript (_OUTRO),
// Glushkov com as repetições finitas expandidas (até 100 posições), determinismo dentro de repetição e ambiguidade
// acumulada de até 4 nas demais posições; até 200 caracteres e 12 quantificadores.
const RX_ASCII = 128, RX_OUTRO = 128, RX_MAX = 200, RX_MAX_QUANT = 12, RX_MAX_REP = 20, RX_MAX_POSICOES = 100, RX_MAX_AMBIGUIDADE = 4;
const rxFaixa = (a: number, b: number) => { const o = new Set<number>(); for (let x = a; x <= b; x++) o.add(x); return o; };
const RX_TODOS = rxFaixa(0, RX_ASCII);
const rxMenos = (a: Set<number>, b: Set<number>) => new Set([...a].filter((x) => !b.has(x)));
const rxMais = (a: Set<number>, x: number) => new Set([...a, x]);
const RX_DIGITOS = rxFaixa(48, 57);
const RX_PALAVRA = new Set([...rxFaixa(48, 57), ...rxFaixa(65, 90), ...rxFaixa(97, 122), 95]);
const RX_ESPACO = new Set([9, 10, 11, 12, 13, 32, RX_OUTRO]);
const RX_ESCAPE_CLASSE: Record<string, Set<number>> = { d: RX_DIGITOS, D: rxMenos(RX_TODOS, RX_DIGITOS), w: RX_PALAVRA, W: rxMenos(RX_TODOS, RX_PALAVRA),
  s: RX_ESPACO, S: rxMais(rxMenos(RX_TODOS, RX_ESPACO), RX_OUTRO) };
const RX_PONTUACAO = new Set("\\/.-+*?()[]{}|^$!:,;=@#&%~'\"<> ");
const rxVisivel = (ch: string) => { const c = ch.charCodeAt(0); return c >= 32 && c < 127; };
const rxHex = (ch: string) => (ch.codePointAt(0) ?? 0).toString(16).toUpperCase().padStart(4, "0");
const rxDobra = (conj: Set<number>) => {
  const out = new Set(conj);
  for (const c of conj) {
    if (c >= 65 && c <= 90) { out.add(c + 32); out.add(RX_OUTRO); } else if (c >= 97 && c <= 122) { out.add(c - 32); out.add(RX_OUTRO); }
  }
  return out;
};
type NoRx = ["atomo", Set<number>, number, number | null] | ["seq", NoRx[]] | ["alt", NoRx[]] | ["opc", NoRx];
type Glushkov = [boolean, Set<number>, Set<number>];

class AnaliseRegex {
  i = 0;
  quant = 0;
  pos: Set<number>[] = [];
  repete: boolean[] = [];
  follow: Set<number>[] = [];
  c: string[];
  constructor(corpo: string, private linha: number, private dobrar: boolean) { this.c = [...corpo]; }
  erro(motivo: string): never { return gErro(this.linha, `expressão regular ${motivo}`); }
  fim() { return this.i >= this.c.length; }
  ver() { return this.i < this.c.length ? (this.c[this.i] as string) : ""; }
  comeca(x: string) { return this.c.slice(this.i, this.i + x.length).join("") === x; }
  analisar(): NoRx { const no = this.alternativa(); if (!this.fim()) this.erro(`com '${this.ver()}' fora de lugar`); return no; }
  alternativa(): NoRx {
    const ramos = [this.sequencia()];
    while (this.ver() === "|") { this.i += 1; ramos.push(this.sequencia()); }
    return ramos.length === 1 ? (ramos[0] as NoRx) : ["alt", ramos];
  }
  sequencia(): NoRx {
    const itens: NoRx[] = [];
    while (!this.fim() && !"|)".includes(this.ver())) itens.push(this.item());
    return ["seq", itens];
  }
  item(): NoRx {
    const ch = this.ver();
    if (ch === "(") {
      this.i += 1;
      if (this.comeca("?")) {
        if (!this.comeca("?:")) this.erro("com grupo especial (lookaround, nome ou modificador) não permitido");
        this.i += 2;
      }
      const dentro = this.alternativa();
      if (this.ver() !== ")") this.erro("com grupo sem fim");
      this.i += 1;
      const q = this.quantificador();
      if (q === null) return dentro;
      if (!(q[0] === 0 && q[1] === 1)) this.erro("com grupo repetido (risco de backtracking catastrófico)");
      return ["opc", dentro];
    }
    if (ch === "^" || ch === "$") {
      this.i += 1;
      if (["?", "*", "+", "{"].includes(this.ver())) this.erro("com âncora quantificada");
      return ["seq", []];
    }
    const conj = this.atomo();
    const q = this.quantificador() ?? [1, 1];
    return ["atomo", this.dobrar ? rxDobra(conj) : conj, q[0], q[1]];
  }
  atomo(): Set<number> {
    const ch = this.ver();
    if (ch === "[") return this.classe();
    if (ch === "\\") return this.escape();
    if ("?*+{".includes(ch)) this.erro("com quantificador sem átomo");
    if ("])}".includes(ch)) this.erro(`com '${ch}' sem par`);
    if (!rxVisivel(ch)) this.erro(`com caractere fora do ASCII visível (U+${rxHex(ch)})`);
    this.i += 1;
    if (ch === ".") return rxMenos(RX_TODOS, new Set([10, 13]));
    return new Set([ch.charCodeAt(0)]);
  }
  escape(): Set<number> {
    if (this.i + 1 >= this.c.length) this.erro("com escape no fim");
    const e = this.c[this.i + 1] as string;
    this.i += 2;
    if (Object.hasOwn(RX_ESCAPE_CLASSE, e)) return RX_ESCAPE_CLASSE[e] as Set<number>;
    if (RX_PONTUACAO.has(e)) return new Set([e.charCodeAt(0)]);
    return this.erro(`com escape não permitido (\\${e})`);
  }
  classe(): Set<number> {
    this.i += 1;
    const neg = this.ver() === "^";
    if (neg) this.i += 1;
    // A17-01: no JavaScript, "]" logo depois de "[" ou "[^" fecha a classe ([] não casa nada; [^] casa qualquer caractere)
    if (this.ver() === "]") this.erro("com classe vazia ou [^] (no JavaScript, [] não casa nada e [^] casa qualquer caractere)");
    const conj = new Set<number>();
    let primeiro = true;
    for (;;) {
      if (this.fim()) this.erro("com classe sem fim");
      const ch = this.ver();
      if (ch === "]" && !primeiro) { this.i += 1; break; }
      if (ch === "[") this.erro("com '[' dentro de classe");
      if (ch === "\\") {
        for (const x of this.escape()) conj.add(x);
        primeiro = false;
        // A18-01: no JavaScript, "\X-Y" dentro de classe é uma FAIXA (ou erro), não "\X", "-" e "Y"
        if (this.ver() === "-" && this.i + 1 < this.c.length && this.c[this.i + 1] !== "]") this.erro("com faixa cujo extremo é um escape (a leitura do JavaScript, anexo B, não é a do modelo)");
        continue;
      }
      if (!rxVisivel(ch)) this.erro(`com caractere fora do ASCII visível (U+${rxHex(ch)})`);
      this.i += 1;
      // A18-01/A18-02: "X-\Y" é uma faixa até o caractere escapado no JavaScript (e pode ser inválida no V8)
      if (this.ver() === "-" && this.i + 1 < this.c.length && this.c[this.i + 1] === "\\") this.erro("com faixa cujo extremo é um escape (a leitura do JavaScript, anexo B, não é a do modelo)");
      if (this.ver() === "-" && this.i + 1 < this.c.length && !"]\\".includes(this.c[this.i + 1] as string)) {
        const fim = this.c[this.i + 1] as string;
        this.i += 2;
        if (!rxVisivel(fim)) this.erro(`com caractere fora do ASCII visível (U+${rxHex(fim)})`);
        const a = ch.charCodeAt(0), b = fim.charCodeAt(0);
        if (b < a) this.erro("com faixa invertida em classe");
        for (let x = a; x <= b; x++) conj.add(x);
      } else conj.add(ch.charCodeAt(0));
      primeiro = false;
    }
    // A18: com a flag i, a dobra vem ANTES da negação ([^z]/i não casa nem z nem Z no JavaScript)
    const base = neg && this.dobrar ? rxDobra(conj) : conj;
    // A16-05: a negação de um conjunto modelado nunca cobre TODO o não ASCII, então continua podendo casar fora dele
    return neg ? rxMais(rxMenos(RX_TODOS, base), RX_OUTRO) : base;
  }
  quantificador(): [number, number | null] | null {
    const ch = this.ver();
    let q: [number, number | null];
    if (ch === "?") q = [0, 1];
    else if (ch === "*") q = [0, null];
    else if (ch === "+") q = [1, null];
    else if (ch === "{") {
      const m = /^\{([0-9]{1,3})(,([0-9]{0,3}))?\}/.exec(this.c.slice(this.i).join(""));
      if (!m) return this.erro("com '{' que não é quantificador");
      const lo = Number(m[1]);
      const hi = m[2] === undefined ? lo : (m[3] === "" ? null : Number(m[3]));
      if (lo > RX_MAX_REP || (hi !== null && (hi > RX_MAX_REP || hi < lo))) this.erro(`com repetição acima de ${RX_MAX_REP} ou invertida`);
      this.i += [...m[0]].length - 1;
      q = [lo, hi];
    } else return null;
    this.i += 1;
    this.quant += 1;
    if (this.quant > RX_MAX_QUANT) this.erro(`com mais de ${RX_MAX_QUANT} quantificadores`);
    if (["?", "*", "+", "{"].includes(this.ver())) this.erro("com quantificador duplo ou preguiçoso");
    return q;
  }
  // construção de Glushkov com as repetições expandidas (mesma ordem de criação das posições do Python)
  posicao(conj: Set<number>, repete: boolean): Glushkov {
    if (this.pos.length >= RX_MAX_POSICOES) this.erro(`com mais de ${RX_MAX_POSICOES} posições depois de expandir as repetições`);
    this.pos.push(conj); this.repete.push(repete); this.follow.push(new Set());
    const k = this.pos.length - 1;
    return [false, new Set([k]), new Set([k])];
  }
  seqG(partes: (() => Glushkov)[]): Glushkov {
    let n = true; let f = new Set<number>(), l = new Set<number>();
    for (const parte of partes) {
      const [pn, pf, pl] = parte();
      for (const x of l) for (const y of pf) (this.follow[x] as Set<number>).add(y);
      if (n) f = new Set([...f, ...pf]);
      l = pn ? new Set([...l, ...pl]) : new Set(pl);
      n = n && pn;
    }
    return [n, f, l];
  }
  opcG(parte: () => Glushkov): Glushkov { const [, f, l] = parte(); return [true, f, l]; }
  cadeiaOpcional(conj: Set<number>, k: number): Glushkov {
    if (k === 0) return [true, new Set(), new Set()];
    return this.opcG(() => this.seqG([() => this.posicao(conj, false), () => this.cadeiaOpcional(conj, k - 1)]));
  }
  estrela(conj: Set<number>): Glushkov {
    const [, f, l] = this.posicao(conj, true);
    for (const x of l) for (const y of f) (this.follow[x] as Set<number>).add(y);
    return [true, f, l];
  }
  expandir(no: NoRx): Glushkov {
    if (no[0] === "atomo") {
      const [, conj, lo, hi] = no;
      const partes: (() => Glushkov)[] = [];
      for (let k = 0; k < lo; k++) partes.push(() => this.posicao(conj, false));
      if (hi === null) partes.push(() => this.estrela(conj));
      else if (hi > lo) partes.push(() => this.cadeiaOpcional(conj, hi - lo));
      return this.seqG(partes);
    }
    if (no[0] === "opc") { const filho = no[1]; return this.opcG(() => this.expandir(filho)); }
    if (no[0] === "alt") {
      let n = false; const f = new Set<number>(), l = new Set<number>();
      for (const r of no[1]) { const [rn, rf, rl] = this.expandir(r); n = n || rn; rf.forEach((x) => f.add(x)); rl.forEach((x) => l.add(x)); }
      return [n, f, l];
    }
    return this.seqG(no[1].map((p) => () => this.expandir(p)));
  }
  ramificacao(sucessores: Set<number>): number {
    let maior = sucessores.size ? 1 : 0;
    for (let c = 0; c <= RX_ASCII; c++) {
      let k = 0;
      for (const y of sucessores) if ((this.pos[y] as Set<number>).has(c)) k += 1;
      maior = Math.max(maior, k);
    }
    return maior;
  }
}

/** A18 (19ª etapa): mesma função de gramatica_nivel1.modelo_classe (regressão diferencial contra o V8). */
export function analisarClasseRegex(classe: string, dobrar = false): [string | null, number[] | null] {
  const r = new AnaliseRegex(classe, 1, dobrar);
  try {
    if (!classe.startsWith("[")) r.erro("sem classe");
    const conj = r.classe();
    if (!r.fim()) r.erro(`com '${r.ver()}' fora de lugar`);
    return [null, [...(dobrar ? rxDobra(conj) : conj)].sort((a, b) => a - b)];
  } catch (e) {
    if (e instanceof RecusaGramatica) return [e.message, null];
    throw e;
  }
}

function conferirRegex(literal: string, linha: number) {
  const fim = literal.lastIndexOf("/");
  const corpo = literal.slice(1, fim), flags = literal.slice(fim + 1);
  if (flags !== "" && flags !== "i") gErro(linha, `expressão regular com flags não permitidas (${flags})`);
  if ([...corpo].length > RX_MAX) gErro(linha, `expressão regular com mais de ${RX_MAX} caracteres`);
  if (!corpo) gErro(linha, "expressão regular vazia");
  const r = new AnaliseRegex(corpo, linha, flags.includes("i"));
  const raiz = r.analisar();
  const [, primeiros] = r.expandir(raiz);
  let produto = Math.max(1, r.ramificacao(primeiros));
  for (let x = 0; x < r.pos.length; x++) {
    const b = r.ramificacao(r.follow[x] as Set<number>);
    if (r.repete[x]) {
      if (b > 1) gErro(linha, "expressão regular ambígua dentro de repetição (risco de backtracking)");
    } else {
      produto *= Math.max(1, b);
      if (produto > RX_MAX_AMBIGUIDADE) gErro(linha, `expressão regular com ambiguidade acumulada acima de ${RX_MAX_AMBIGUIDADE} (risco de backtracking)`);
    }
  }
}

// A16-07 (17ª etapa): terminadores de linha do ECMAScript (LF, CR, U+2028, U+2029; CRLF conta como um) — mesma regra e
// mesmas mensagens de gramatica_nivel1.py (_conferir_bruto e tokens). A análise roda sobre o texto BRUTO.
const G_TERMINADORES_PROIBIDOS = /\r(?!\n)|[\u2028\u2029]/;
const G_MAX_TOKENS = 3000, G_MAX_REGEX = 16, G_MAX_LISTA = 16;
// A17-02: limites do módulo inteiro (bytes UTF-8 do arquivo, antes de qualquer análise) e de cada texto entre aspas
const G_MAX_BYTES = 8192, G_MAX_TEXTO = 200;
const G_LITERAL_TOPO = new Set(["num", "str", "regex"]);
const gLinhaEm = (texto: string, k: number) => 1 + (texto.slice(0, k).match(/\r\n|\n/g) ?? []).length;

function gConferirBruto(texto: string) {
  const m = G_TERMINADORES_PROIBIDOS.exec(texto);
  if (m) gErro(gLinhaEm(texto, m.index), `terminador de linha não permitido no nível 1 (U+${rxHex(m[0])})`);
  for (const marca of ["<!--", "-->"]) {
    const k = texto.indexOf(marca);
    if (k >= 0) gErro(gLinhaEm(texto, k), `comentário de HTML não permitido (${marca})`);
  }
}

/** A20-01/A21-01: mesma regra e mensagem de gramatica_nivel1._conferir_comentario (@ts..., eslint..., todo ///). */
function gConferirComentario(corpo: string, linha: number, deLinha: boolean) {
  if (G_DIRETIVA.test(corpo) || (deLinha && corpo.startsWith("/"))) gErro(linha, "comentário com diretiva do TypeScript ou do ESLint não permitido (@ts..., eslint..., ///)");
}

function gTokens(texto: string): Tok[] {
  gConferirBruto(texto);
  const out: Tok[] = [];
  let i = 0, linha = 1, regexes = 0;
  const n = texto.length;
  while (i < n) {
    if (out.length > G_MAX_TOKENS) gErro(linha, `arquivo com mais de ${G_MAX_TOKENS} símbolos (grande demais para o nível 1)`);
    const c = texto.charAt(i);
    if (c === "\n") { linha += 1; i += 1; continue; }
    if (c === "\r") { i += 1; continue; }   // só sobra CR seguido de LF (CRLF): um terminador só
    if (c === " " || c === "\t") { i += 1; continue; }
    if (texto.startsWith("//", i)) { let j = i; while (j < n && texto.charAt(j) !== "\n" && texto.charAt(j) !== "\r") j += 1; gConferirComentario(texto.slice(i + 2, j), linha, true); i = j; continue; }
    if (texto.startsWith("/*", i)) {
      const j = texto.indexOf("*/", i + 2);
      if (j < 0) gErro(linha, "comentário sem fim");
      gConferirComentario(texto.slice(i + 2, j), linha, false);
      linha += texto.slice(i, j).split("\n").length - 1;
      i = j + 2;
      continue;
    }
    if (c === "`") gErro(linha, "template literal não permitido");
    if (/[A-Za-z_$]/.test(c)) {
      let j = i + 1;
      while (j < n && /[A-Za-z0-9_$]/.test(texto.charAt(j))) j += 1;
      const nome = texto.slice(i, j);
      if (G_BANIDOS.has(nome)) gErro(linha, `identificador proibido (${nome})`);
      out.push(["nome", nome, linha]);
      i = j;
      continue;
    }
    if (c >= "0" && c <= "9") {
      const m = /^[0-9]+(\.[0-9]+)?/.exec(texto.slice(i)) as RegExpExecArray;
      const inteira = m[1] !== undefined ? m[0].slice(0, m[0].length - m[1].length) : m[0];
      if (inteira.length > 1 && c === "0") gErro(linha, "número com zero à esquerda não permitido (no módulo do JavaScript é erro de sintaxe)");   // A26-OBS-01
      out.push(["num", m[0], linha]);
      i += m[0].length;
      if (i < n && /[A-Za-z_$0-9]/.test(texto.charAt(i))) gErro(linha, "número em formato não permitido");
      if (m[1] === undefined && i < n && texto.charAt(i) === ".") gErro(linha, "ponto logo depois de número inteiro não permitido (o JavaScript lê o ponto como parte do número)");   // A26-OBS-01
      continue;
    }
    if (c === '"' || c === "'") {
      let j = i + 1;
      while (j < n && texto.charAt(j) !== c) {
        const ch = texto.charAt(j);
        if (ch === "\n" || ch === "\r") gErro(linha, "string sem fim");
        if (!rxVisivel(ch)) gErro(linha, `caractere não permitido em string (U+${rxHex(texto.slice(j))})`);
        if (ch === "\\") j += 1;
        j += 1;
      }
      if (j >= n) gErro(linha, "string sem fim");
      const valor = texto.slice(i + 1, j);
      if (valor.length > G_MAX_TEXTO) gErro(linha, `texto com mais de ${G_MAX_TEXTO} caracteres (grande demais para o nível 1)`);
      if (valor.includes("\\")) gErro(linha, "escape em string não permitido");
      if (G_BANIDO_EM_TEXTO.test(valor)) gErro(linha, "string com nome proibido");
      if (valor.includes("://") || valor.includes("//")) gErro(linha, "endereço em string não permitido");
      out.push(["str", valor, linha]);
      i = j + 1;
      continue;
    }
    const ult = out[out.length - 1];
    if (c === "/" && (!ult || (ult[0] === "pont" && G_ANTES_DE_REGEX.has(ult[1])) || (ult[0] === "nome" && ult[1] === "return"))) {
      let j = i + 1, classe = false;
      while (j < n) {
        const ch = texto.charAt(j);
        if (ch === "\n" || ch === "\r") gErro(linha, "expressão regular sem fim");
        if (!rxVisivel(ch)) gErro(linha, `caractere não permitido em expressão regular (U+${rxHex(texto.slice(j))})`);
        if (ch === "\\") {
          if (j + 1 < n && !rxVisivel(texto.charAt(j + 1))) gErro(linha, `caractere não permitido em expressão regular (U+${rxHex(texto.slice(j + 1))})`);
          j += 2;
          continue;
        }
        if (ch === "[") classe = true;
        else if (ch === "]") classe = false;
        else if (ch === "/" && !classe) break;
        j += 1;
      }
      if (j >= n) gErro(linha, "expressão regular sem fim");
      let k = j + 1;
      while (k < n && "gimsuy".includes(texto.charAt(k))) k += 1;
      const corpo = texto.slice(i, k);
      if (G_BANIDO_EM_TEXTO.test(corpo)) gErro(linha, "expressão regular com nome proibido");
      regexes += 1;
      if (regexes > G_MAX_REGEX) gErro(linha, `mais de ${G_MAX_REGEX} expressões regulares no arquivo`);
      conferirRegex(corpo, linha);   // A16-05
      out.push(["regex", corpo, linha]);
      i = k;
      continue;
    }
    const maior = gMaiorPontuador(texto, i);
    if (maior !== null && !G_PONTUACAO.includes(maior)) gErro(linha, `operador ${maior} não permitido no nível 1 (o JavaScript lê ${maior} como um símbolo só)`);
    const p = G_PONTUACAO.find((x) => texto.startsWith(x, i));
    if (p !== undefined && maior !== null && p !== maior) gErro(linha, `operador ${maior} não permitido no nível 1 (o JavaScript lê ${maior} como um símbolo só)`);
    if (p === undefined) gErro(linha, `caractere não permitido (U+${(texto.codePointAt(i) ?? 0).toString(16).toUpperCase().padStart(4, "0")})`);
    out.push(["pont", p as string, linha]);
    i += (p as string).length;
  }
  return out;
}

const G_NIVEIS = [["||"], ["&&"], ["===", "!=="], ["<", "<=", ">", ">="], ["+", "-"], ["*", "/", "%"]];

class ParserGramatica {
  i = 0;
  funcoes = new Set<string>();
  exportados: Record<string, string> = {};
  escopo = new Map<string, string>();   // nome → "valor" | "regex" | "regexes" (A15-03)
  atual: string | null = null;           // A15-03: grafo de chamadas
  chamadas = new Set<string>();
  objetos: number[] = [];                // A15-03: posição de cada objeto literal
  profFor = 0;                           // A16-05 (custo): profundidade de for na função atual
  comFor = new Set<string>();            // funções que têm for
  chamadasEmFor = new Set<string>();     // (quem chama, função local chamada) dentro de um for
  topo = false;                          // A17-02: declarando uma const no topo do módulo (roda na importação)
  faixas: [string, number, number, number][] = [];   // A20-01: (nome, primeiro símbolo, depois do último, linha) de cada função
  chamadasLista: [string, string][] = [];            // A20-01: (quem chama, função local chamada), uma por chamada escrita
  constructor(private t: Tok[]) {}
  ver(k = 0): Tok { const j = this.i + k; return j < this.t.length ? (this.t[j] as Tok) : ["fim", "", this.t.length ? (this.t[this.t.length - 1] as Tok)[2] : 1]; }
  eh(tipo: string, valor?: string, k = 0) { const x = this.ver(k); return x[0] === tipo && (valor === undefined || x[1] === valor); }
  come(tipo: string, valor?: string): Tok {
    const x = this.ver();
    if (x[0] !== tipo || (valor !== undefined && x[1] !== valor)) gErro(x[2], `esperado ${valor || tipo}, encontrado ${x[1] || x[0]}`);
    this.i += 1;
    return x;
  }
  nomeLivre(): Tok {
    const x = this.come("nome");
    if (G_PALAVRAS.has(x[1]) || Object.hasOwn(G_GLOBAIS, x[1])) gErro(x[2], `nome reservado (${x[1]})`);
    return x;
  }  /** A21-02: mesma regra e mensagem de gramatica_nivel1._Parser.nome_novo. */
  /** A26-OBS-01: mesma regra e mensagem de gramatica_nivel1._Parser.nome_de_ligacao. */
  nomeDeLigacao(): Tok {
    const x = this.nomeLivre();
    if (G_RESERVADAS_JS.has(x[1])) gErro(x[2], `palavra reservada do JavaScript como nome (${x[1]})`);
    return x;
  }
  nomeNovo(): Tok {
    const x = this.nomeDeLigacao();
    if (this.funcoes.has(x[1])) gErro(x[2], `nome ${x[1]} já é de uma função do arquivo`);
    // A22-01: nome local declarado uma vez só por função (mesma regra de gramatica_nivel1._Parser.nome_novo)
    if (!this.topo && this.escopo.has(x[1])) gErro(x[2], `nome ${x[1]} declarado mais de uma vez na função`);
    return x;
  }

  programa(): Record<string, string> {
    for (let k = 0; k < this.t.length - 1; k++) {
      const a = this.t[k] as Tok, b = this.t[k + 1] as Tok;
      if (a[0] === "nome" && a[1] === "function" && b[0] === "nome") {
        if (this.funcoes.has(b[1])) gErro(b[2], `função ${b[1]} declarada mais de uma vez`);   // A21-02
        this.funcoes.add(b[1]);
      }
    }
    let globaisConst = new Map<string, string>();
    while (!this.eh("fim")) {
      if (this.eh("nome", "export")) { this.come("nome", "export"); this.funcao(true); }
      else if (this.eh("nome", "function")) this.funcao(false);
      else if (this.eh("nome", "const")) {
        this.escopo = new Map(globaisConst); this.atual = null;
        this.topo = true; this.declaracao(); this.topo = false;
        globaisConst = new Map([...globaisConst, ...this.escopo]);
      }
      else { const x = this.ver(); gErro(x[2], `declaração não permitida no topo (${x[1]})`); }
    }
    return this.exportados;
  }
  funcao(exportada: boolean) {
    const inicio = this.i;
    const x0 = this.come("nome", "function");
    const nome = this.nomeDeLigacao()[1];
    const ini = this.i;
    this.escopo = new Map();
    this.atual = nome;
    this.come("pont", "(");
    if (!this.eh("pont", ")")) {
      for (;;) {
        this.escopo.set(this.nomeNovo()[1], "valor");
        if (this.eh("pont", ":")) { this.come("pont", ":"); this.tipo(); }
        if (!this.eh("pont", ",")) break;
        this.come("pont", ",");
      }
    }
    this.come("pont", ")");
    if (this.eh("pont", ":")) { this.come("pont", ":"); this.tipo(); }
    const assinatura = this.t.slice(ini, this.i).map((x) => x[1]).join(" ");
    if (exportada) this.exportados[nome] = assinatura;
    this.bloco();
    this.faixas.push([nome, inicio, this.i, x0[2]]);
  }
  tipoValor(ini: number, fim: number): string {
    const trecho = this.t.slice(ini, fim);
    if (trecho.length === 1 && (trecho[0] as Tok)[0] === "regex") return "regex";
    if (trecho.length >= 3 && (trecho[0] as Tok)[0] === "pont" && (trecho[0] as Tok)[1] === "[" && (trecho[trecho.length - 1] as Tok)[0] === "pont" && (trecho[trecho.length - 1] as Tok)[1] === "]") {
      const meio = trecho.slice(1, -1);
      if (meio.length % 2 === 1 && meio.every((x, k) => (k % 2 === 0 && x[0] === "regex") || (k % 2 === 1 && x[0] === "pont" && x[1] === ","))) return "regexes";
    }
    return "valor";
  }
  ciclo(): string[] | null {
    const grafo = new Map<string, Set<string>>();
    for (const par of this.chamadas) { const [a, b] = JSON.parse(par) as [string, string]; const s = grafo.get(a) ?? new Set<string>(); s.add(b); grafo.set(a, s); }
    const ordem = (xs: Iterable<string>) => [...xs].sort((p, q) => (p < q ? -1 : p > q ? 1 : 0));
    for (const ini of ordem(grafo.keys())) {
      const pilha: [string, string[]][] = [[ini, [ini]]];
      const vistos = new Set<string>();
      while (pilha.length) {
        const [atual, caminho] = pilha.pop() as [string, string[]];
        for (const prox of ordem(grafo.get(atual) ?? []).reverse()) {
          if (prox === ini) return [...caminho, ini];
          if (!vistos.has(prox)) { vistos.add(prox); pilha.push([prox, [...caminho, prox]]); }
        }
      }
    }
    return null;
  }
  /** A17-02: mesma regra e mensagem de gramatica_nivel1._Parser.literal_de_topo (topo só com dado literal). */
  literalDeTopo(ini: number, fim: number) {
    for (const [k, [tp, v, linha]] of this.t.slice(ini, fim).entries()) {
      const ant = this.t[ini + k - 1] as Tok;
      if (tp === "pont" && v === "-" && k > 0 && !(ant[0] === "pont" && (ant[1] === "[" || ant[1] === ","))) gErro(linha, "inicializador no topo do módulo com operador (-): o topo roda na importação");
      if (G_LITERAL_TOPO.has(tp) || (tp === "nome" && ["null", "true", "false"].includes(v)) || (tp === "pont" && ["[", "]", ",", "-"].includes(v))) continue;
      gErro(linha, `inicializador no topo do módulo que não é dado literal (${v}): o topo roda na importação`);
    }
  }
  /** A16-05 (custo do nível 1): mesma regra e mesmas mensagens de gramatica_nivel1._Parser.custo. */
  custo(): string | null {
    const pares = (xs: Set<string>) => [...xs].map((p) => JSON.parse(p) as [string, string]).sort((p, q) => (p[0] < q[0] ? -1 : p[0] > q[0] ? 1 : p[1] < q[1] ? -1 : p[1] > q[1] ? 1 : 0));
    const chamam = new Set(pares(this.chamadas).map(([a]) => a));
    for (const [a, b] of pares(this.chamadas)) if (chamam.has(b)) return `função local ${b} chama outra função local e é chamada por ${a} (custo multiplicado)`;
    for (const [a, b] of pares(this.chamadasEmFor)) if (this.comFor.has(b)) return `função ${b}, que tem for, chamada dentro de for em ${a} (custo multiplicado)`;
    // A20-01: função com for não é chamada por outra função do arquivo
    for (const [a, b] of pares(this.chamadas)) if (this.comFor.has(b)) return `função ${b}, que tem for, chamada por ${a} (custo multiplicado)`;
    return null;
  }
  tipo() { this.tipoPrimario(); while (this.eh("pont", "|")) { this.come("pont", "|"); this.tipoPrimario(); } }
  tipoPrimario() {
    const x = this.ver();
    if (x[0] === "nome" && G_TIPOS.has(x[1])) this.i += 1;
    else if (this.eh("pont", "{")) {
      this.come("pont", "{");
      const chaves = new Set<string>();
      while (!this.eh("pont", "}")) {
        const k = this.nomeLivre();
        if (chaves.has(k[1])) gErro(k[2], `chave ${k[1]} repetida no tipo objeto`);   // A23-01
        chaves.add(k[1]);
        if (this.eh("pont", "?")) this.come("pont", "?");
        this.come("pont", ":");
        this.tipo();
        if (this.eh("pont", ";") || this.eh("pont", ",")) this.i += 1;
        else if (!this.eh("pont", "}")) gErro(this.ver()[2], "membro de tipo objeto sem separador (use ; ou , entre os membros)");   // A24-02
      }
      this.come("pont", "}");
    } else gErro(x[2], `tipo não permitido (${x[1]})`);
    while (this.eh("pont", "[") && this.eh("pont", "]", 1)) this.i += 2;
  }
  bloco() { this.come("pont", "{"); while (!this.eh("pont", "}")) this.instrucao(); this.come("pont", "}"); }
  declaracao() {
    this.come("nome", "const");
    for (;;) {
      const xn = this.nomeNovo();
      const nome = xn[1];
      if (this.topo && this.escopo.has(nome)) gErro(xn[2], `const ${nome} declarada mais de uma vez no topo do módulo`);
      if (this.eh("pont", ":")) { this.come("pont", ":"); this.tipo(); }
      this.come("pont", "=");
      const ini = this.i;
      this.expr();
      if (this.topo) this.literalDeTopo(ini, this.i);
      this.escopo.set(nome, this.tipoValor(ini, this.i));
      if (!this.eh("pont", ",")) break;
      this.come("pont", ",");
    }
    this.come("pont", ";");
  }
  /** A23-01: mesma regra e mensagem de gramatica_nivel1._Parser.corpo. */
  corpo(de: string) {
    if (this.eh("nome", "const")) gErro(this.ver()[2], `declaração const como corpo de ${de} sem chaves (use um bloco { })`);
    this.instrucao();
  }
  instrucao() {
    if (this.eh("nome", "const")) this.declaracao();
    else if (this.eh("nome", "if")) {
      this.come("nome", "if"); this.come("pont", "("); this.expr(); this.come("pont", ")"); this.corpo("if");
      if (this.eh("nome", "else")) { this.come("nome", "else"); this.corpo("else"); }
    } else if (this.eh("nome", "for")) {
      const x = this.come("nome", "for");
      if (this.profFor) gErro(x[2], "for dentro de for não permitido (custo multiplicado)");
      if (this.atual !== null) this.comFor.add(this.atual);
      this.come("pont", "("); this.come("nome", "const");
      const nome = this.nomeNovo()[1];
      this.come("nome", "of");
      const ini = this.i;
      this.expr(); this.come("pont", ")");
      const fonte = this.t.slice(ini, this.i - 1);
      this.escopo.set(nome, fonte.length === 1 && (fonte[0] as Tok)[0] === "nome" && this.escopo.get((fonte[0] as Tok)[1]) === "regexes" ? "regex" : "valor");
      this.profFor += 1;
      this.corpo("for");
      this.profFor -= 1;
    } else if (this.eh("nome", "return")) {
      const xr = this.come("nome", "return");
      // A24-01: mesma regra e mensagem de gramatica_nivel1 (produção restrita do JavaScript)
      if (this.ver()[2] !== xr[2]) gErro(this.ver()[2], "quebra de linha logo depois de return (o JavaScript encerraria o return ali e devolveria undefined)");
      if (!this.eh("pont", ";")) this.expr();
      this.come("pont", ";");
    } else if (this.eh("pont", "{")) this.bloco();
    else { const x = this.ver(); gErro(x[2], `instrução não permitida (${x[1] || x[0]})`); }
  }
  expr() { this.binaria(0); }
  binaria(nivel: number): void {
    if (nivel === G_NIVEIS.length) { this.unaria(); return; }
    this.binaria(nivel + 1);
    while (this.ver()[0] === "pont" && (G_NIVEIS[nivel] as string[]).includes(this.ver()[1])) {
      if (this.ver()[1] === "+") gErro(this.ver()[2], "operador + não permitido no nível 1 (concatenação pode multiplicar o tamanho do texto)");
      // A26-OBS-01: mesma regra e mensagem de gramatica_nivel1._Parser.binaria
      if (this.ver()[1] === ">" && (this.eh("pont", "(", 1) || this.ver(1)[2] !== this.ver()[2])) gErro(this.ver()[2], "comparação com > seguida de ( ou de quebra de linha (o TypeScript lê < … > como argumentos de tipo)");
      this.i += 1;
      this.binaria(nivel + 1);
    }
  }
  unaria(): void { if (this.eh("pont", "!") || this.eh("pont", "-")) { this.i += 1; this.unaria(); return; } this.posfixa(); }
  posfixa() {
    let tipo = this.primaria();
    for (;;) {
      if (this.eh("pont", ".")) {
        this.come("pont", ".");
        const x = this.come("nome");
        if (tipo === "math") {
          if (!G_MEMBROS_MATH.has(x[1])) gErro(x[2], `Math.${x[1]} não permitido`);
          this.come("pont", "("); this.argumentos(); tipo = "valor"; continue;
        }
        if (tipo !== "valor") gErro(x[2], "acesso a membro não permitido aqui");
        if (x[1] === "match") {
          // A15-03: String.prototype.match converte texto em expressão regular sem conferência; só regex literal
          this.come("pont", "(");
          const a = this.ver();
          if (!(a[0] === "regex" || (a[0] === "nome" && this.escopo.get(a[1]) === "regex")) || !this.eh("pont", ")", 1)) gErro(a[2], "match só com expressão regular literal");
          this.i += 1;
          this.come("pont", ")");
        } else if (G_METODOS.has(x[1])) { this.come("pont", "("); this.argumentos(); }
        else if (!G_PROPRIEDADES.has(x[1])) gErro(x[2], `membro não permitido (${x[1]})`);
        tipo = "valor";
      } else if (this.eh("pont", "[")) {
        const x = this.come("pont", "[");
        if (tipo !== "valor") gErro(x[2], "índice não permitido aqui");
        if (!this.eh("num")) gErro(x[2], "acesso calculado a propriedade (só índice numérico literal)");
        this.come("num"); this.come("pont", "]");
      } else if (this.eh("pont", "(")) {
        const x = this.come("pont", "(");
        if (tipo !== "chamavel" && tipo !== "funcao") gErro(x[2], "chamada não permitida");
        this.argumentos();
        tipo = "valor";
      } else break;
    }
    if (tipo !== "valor") gErro(this.ver()[2], "uso de função ou objeto global sem chamada permitida");
  }
  argumentos() {
    if (!this.eh("pont", ")")) { for (;;) { this.expr(); if (!this.eh("pont", ",")) break; this.come("pont", ","); } }
    this.come("pont", ")");
  }
  primaria(): "math" | "chamavel" | "funcao" | "valor" {
    const x = this.ver();
    if (x[0] === "num" || x[0] === "str" || x[0] === "regex") { this.i += 1; return "valor"; }
    if (x[0] === "nome") {
      if (["null", "true", "false"].includes(x[1])) { this.i += 1; return "valor"; }
      if (Object.hasOwn(G_GLOBAIS, x[1])) { this.i += 1; return G_GLOBAIS[x[1]] === "objeto" ? "math" : "chamavel"; }
      if (this.funcoes.has(x[1])) {
        this.i += 1;
        if (this.atual !== null) {
          this.chamadas.add(JSON.stringify([this.atual, x[1]]));
          this.chamadasLista.push([this.atual, x[1]]);
          if (this.profFor) this.chamadasEmFor.add(JSON.stringify([this.atual, x[1]]));
        }
        return "funcao";
      }
      if (this.escopo.has(x[1])) { this.i += 1; return "valor"; }
      gErro(x[2], `identificador desconhecido ou global não permitido (${x[1]})`);
    }
    if (this.eh("pont", "(")) { this.come("pont", "("); this.expr(); this.come("pont", ")"); return "valor"; }
    if (this.eh("pont", "[")) {
      const x0 = this.come("pont", "[");
      let elementos = 0;
      if (!this.eh("pont", "]")) {
        for (;;) {
          this.expr();
          elementos += 1;
          if (elementos > G_MAX_LISTA) gErro(x0[2], `lista com mais de ${G_MAX_LISTA} elementos (custo multiplicado)`);
          if (!this.eh("pont", ",")) break;
          this.come("pont", ",");
        }
      }
      this.come("pont", "]");
      return "valor";
    }
    if (this.eh("pont", "{")) {
      this.objetos.push(this.i);
      this.come("pont", "{");
      const chavesObj = new Set<string>();
      while (!this.eh("pont", "}")) {
        const k = this.come("nome");
        if (G_PALAVRAS.has(k[1])) gErro(k[2], `chave não permitida (${k[1]})`);
        if (chavesObj.has(k[1])) gErro(k[2], `chave ${k[1]} repetida no objeto literal`);   // A24-03
        chavesObj.add(k[1]);
        if (this.eh("pont", ":")) { this.come("pont", ":"); this.expr(); }
        else if (!this.escopo.has(k[1])) gErro(k[2], `identificador desconhecido (${k[1]})`);
        if (!this.eh("pont", ",")) break;
        this.come("pont", ",");
      }
      this.come("pont", "}");
      return "valor";
    }
    return gErro(x[2], `expressão não permitida (${x[1] || x[0]})`);
  }
}

/** Garantias funcionais (retornos_exigidos) — mesma regra e mesmas mensagens de gramatica_nivel1.garantias: cada
 *  trecho exigido aparece uma única vez token a token (A16-05: tipo e valor; A20-02: único), todo objeto literal fica
 *  dentro de um deles e, fora deles, valem as regras A19-01/A19-02/A20-01 e o orçamento por chamada. */
function garantiasGramatica(parser: ParserGramatica, toks: Tok[], exigidos: readonly string[]) {
  const cobertos = new Set<number>();
  exigidos.forEach((trecho, idx) => {
    const seq = gTokens(trecho);
    const achados: number[] = [];
    for (let k = 0; k <= toks.length - seq.length; k++) {
      if (seq.every((v, j) => (toks[k + j] as Tok)[0] === v[0] && (toks[k + j] as Tok)[1] === v[1])) achados.push(k);
    }
    if (!achados.length) throw new RecusaGramatica(`garantia funcional ausente ou alterada (trecho exigido ${idx + 1} de ${exigidos.length})`);
    if (achados.length > 1) throw new RecusaGramatica(`trecho exigido ${idx + 1} de ${exigidos.length} repetido no arquivo (${achados.length} vezes)`);
    for (let j = achados[0] as number; j < (achados[0] as number) + seq.length; j++) cobertos.add(j);
  });
  for (const k of parser.objetos) if (!cobertos.has(k)) gErro((toks[k] as Tok)[2], "objeto literal fora do retorno validado exigido");
  const eh = (x: Tok | undefined, tp: string, v?: string) => x !== undefined && x[0] === tp && (v === undefined || x[1] === v);
  toks.forEach(([tp, v, linha], k) => {
    if (cobertos.has(k)) return;
    const ant = toks[k - 1];
    if (tp === "regex") gErro(linha, "expressão regular fora do trecho revisado (o código novo do nível 1 não executa expressão regular)");
    if (tp === "nome" && G_SO_NO_TRECHO.has(v) && eh(ant, "pont", "."))
      gErro(linha, `${v} fora do trecho revisado (o código novo do nível 1 não executa expressão regular nem converte maiúsculas e minúsculas)`);
    if (tp === "nome" && v === "for") gErro(linha, "for fora do trecho revisado (o código novo do nível 1 não repete instruções)");
    if (tp === "nome" && v === "decodeURIComponent") gErro(linha, "decodeURIComponent fora do trecho revisado (o código novo do nível 1 não decodifica nem converte listas em texto)");
    if (tp === "pont" && v === "[") {
      const indice = ant !== undefined && ((ant[0] === "nome" && !G_PALAVRAS.has(ant[1])) || eh(ant, "pont", ")") || eh(ant, "pont", "]"))
        && k + 2 < toks.length && eh(toks[k + 1], "num") && eh(toks[k + 2], "pont", "]");
      if (!indice) gErro(linha, "lista fora do trecho revisado (o código novo do nível 1 não cria listas: uma lista convertida em texto multiplica o tamanho)");
    }
    if (tp === "nome" && G_BUSCAS.has(v) && eh(ant, "pont", ".")) {
      if (!(k + 3 < toks.length && eh(toks[k + 1], "pont", "(") && eh(toks[k + 2], "str") && eh(toks[k + 3], "pont", ")")))
        gErro(linha, `${v} fora do trecho revisado só com um texto literal como argumento (limita o que cada busca processa)`);
    }
  });
  // A20-01: orçamento por chamada (mesma conta de gramatica_nivel1.garantias)
  const fora = new Map<string, number>();
  for (const [nome, ini, fim] of parser.faixas) { let c = 0; for (let k = ini; k < fim; k++) if (!cobertos.has(k)) c += 1; fora.set(nome, c); }
  for (const [nome, , , linha] of parser.faixas) {
    let total = fora.get(nome) ?? 0;
    for (const [a, b] of parser.chamadasLista) if (a === nome) total += fora.get(b) ?? 0;
    if (total > G_MAX_TOKENS) gErro(linha, `função ${nome} executa ${total} símbolos fora do trecho revisado por chamada (limite ${G_MAX_TOKENS}: custo multiplicado)`);
  }
}

/** [null, exportados] se o arquivo cabe na gramática do nível 1; [motivo, {}] caso contrário. exigidos (A15-03): os
 *  retornos_exigidos do arquivo na lista do nível 1. A20-03/A20-04: argumento obrigatório e garantias sempre
 *  aplicadas (null/undefined = lista vazia; o que não for lista de textos é recusado), como em gramatica_nivel1.verificar. */
export function verificarGramatica(texto: string, exigidos: readonly string[] | null | undefined): [string | null, Record<string, string>] {
  try {
    const ex: unknown = exigidos ?? [];
    if (!Array.isArray(ex) || !ex.every((x) => typeof x === "string")) throw new RecusaGramatica("retornos_exigidos inválido (precisa ser uma lista de textos)");
    if (new TextEncoder().encode(texto).length > G_MAX_BYTES) throw new RecusaGramatica(`arquivo com mais de ${G_MAX_BYTES} bytes (UTF-8): grande demais para o nível 1`);
    const toks = gTokens(texto);
    const parser = new ParserGramatica(toks);
    const exportados = parser.programa();
    const ciclo = parser.ciclo();
    if (ciclo) throw new RecusaGramatica(`recursão não permitida (${ciclo.join(" → ")})`);
    const motivo = parser.custo();
    if (motivo) throw new RecusaGramatica(motivo);
    garantiasGramatica(parser, toks, ex as string[]);
    return [null, exportados];
  } catch (e) {
    if (e instanceof RecusaGramatica) return [e.message, {}];
    throw e;
  }
}
