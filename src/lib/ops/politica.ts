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

interface Politica {
  zonas: Zona[];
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
