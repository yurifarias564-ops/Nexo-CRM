import { createHash } from "node:crypto";
// Fonte única da política de confiança (área que o agente não pode alterar). O validador em
// Python (.github/ops/politica.py) lê o MESMO arquivo; os testes guardiões conferem que os dois
// lados classificam os mesmos caminhos do mesmo jeito e calculam o mesmo hash.
import politicaJson from "../../../.github/ops/politica.json";

export interface Zona {
  nome: string;
  acao?: "recusar";
  nivel?: 1 | 2 | 3;
  motivo: string;
  padroes?: string[];
  somente_novos?: boolean;
  nome_obrigatorio?: string;
  novos_nivel?: 1 | 2 | 3;
  existentes_nivel?: 1 | 2 | 3;
}

interface RegrasRede {
  menciona_rede: string;
  chamada: string;
  host_literal: string;
  host_calculado: string;
  nivel_destino_conhecido: number;
  nivel_destino_novo: number;
  nivel_destino_calculado: number;
}

interface Politica {
  zonas: Zona[];
  rede: RegrasRede;
  padrao: { acao: "recusar"; motivo: string };
  sql_destrutivo: string;
  sql_permissao: string;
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

/** Mesma tradução de glob que o Python: ** atravessa pastas, * e ? não. */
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

/** Zona de um caminho (sem diferenciar maiúsculas). Nenhuma zona → padrão (recusar). */
export function zonaDoCaminho(path: string): Zona {
  const p = path.toLowerCase();
  for (const z of POLITICA.zonas) if ((z.padroes ?? []).some((x) => rx(x).test(p))) return z;
  return { nome: "desconhecido", ...POLITICA.padrao };
}

export const SQL_DESTRUTIVO = new RegExp(POLITICA.sql_destrutivo, "i");
export const SQL_PERMISSAO = new RegExp(POLITICA.sql_permissao, "i");

// ------------------------------------------------------------------------------------------
// Destino de rede — mesma regra de .github/ops/politica.py (analisar_rede); padrões na política.
// Conservadora: o que não dá para determinar com segurança é nível 3.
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
    const resto = arg.slice(fim + 1).trimStart();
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

/** Achados de rede no texto adicionado: [nível, motivo][] (mesma saída do Python). */
export function analisarRede(texto: string, conhecidos: Set<string>): [number, string][] {
  const r = POLITICA.rede;
  if (!new RegExp(r.menciona_rede).test(texto)) return [];
  const achados: [number, string][] = [];
  for (const m of texto.matchAll(new RegExp(r.chamada, "g"))) {
    const fim = (m.index ?? 0) + m[0].length;
    const motivo = destinoDoArgumento(texto.slice(fim, fim + 400).trimStart());
    if (motivo) achados.push([r.nivel_destino_calculado, motivo]);
  }
  if (new RegExp(r.host_calculado).test(texto)) achados.push([r.nivel_destino_calculado, "host de rede calculado (template literal ou concatenação)"]);
  const hosts = [...new Set([...texto.matchAll(new RegExp(r.host_literal, "g"))].map((m) => (m[1] ?? "").toLowerCase()))].sort();
  const novos = hosts.filter((h) => !conhecidos.has(h));
  if (novos.length) achados.push([r.nivel_destino_novo, `acesso externo a destino novo: ${novos.slice(0, 5).join(", ")}`]);
  if (!achados.length) achados.push([r.nivel_destino_conhecido, "chamada de rede para destino fixo e conhecido"]);
  return achados;
}
