import { createHash } from "node:crypto";
import { POLITICA_SHA, SQL_DESTRUTIVO, SQL_PERMISSAO, zonaDoCaminho } from "./politica";

// Central de Autonomia — funções puras (testadas em tests/unit.test.ts).

export type Severity = "baixa" | "media" | "alta" | "critica";
export type Level = 1 | 2 | 3;

/** Tira dados de cliente e segredos de um texto de erro antes de gravar ou mandar para a IA. */
export function sanitize(text: string, max = 1000): string {
  return String(text ?? "")
    .replace(/\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+/gi, "$1 ***")
    .replace(/\b(sk|pk|rk|eyJ)[A-Za-z0-9._-]{16,}/g, "***")
    .replace(/([?&](?:token|key|apikey|api_key|secret|access_token|client-token|code)=)[^&\s"']+/gi, "$1***")
    .replace(/[\w.+-]+@[\w-]+\.[\w.-]+/g, "<email>")
    .replace(/\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b/g, "<cpf>")
    .replace(/\b\d{2}\.?\d{3}\.?\d{3}\/?\d{4}-?\d{2}\b/g, "<cnpj>")
    .replace(/(?<![-\w])\+?\d{10,13}(?![-\w])/g, "<telefone>")
    .replace(/\b[A-Fa-f0-9]{32,}\b/g, "<hex>")
    .slice(0, max);
}

/** Mesma falha = mesma assinatura (ignora ids, números e textos variáveis). */
export function fingerprint(source: string, message: string): string {
  const norm = sanitize(message.replace(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi, "<id>"), 400)
    .replace(/(["'`]).*?\1/g, "<txt>")
    .replace(/\d+/g, "<n>")
    .replace(/\s+/g, " ")
    .trim()
    .toLowerCase();
  return createHash("sha256").update(`${source}|${norm}`).digest("hex").slice(0, 24);
}

export interface DiffFile {
  path: string;
  added: number;
  removed: number;
  patch?: string;
  /** Preenchidos pelo validador confiável (.github/ops/validate_patch.py, versão da main). */
  novo?: boolean;
  zona?: string;
  nivel?: number;
  motivos?: string[];
}

/**
 * Nível da correção decidido pelo que ela muda — não pelo que a IA diz.
 * Fonte única das regras: .github/ops/politica.json (a mesma que o validador usa).
 * Proteção por padrão: arquivo sem análise do validador, política diferente ou zona proibida → nível 3.
 * Nível 1 só para arquivos da lista explícita (zona "nivel1_lista"). Como teste novo é nível 2 e
 * correção sem teste novo também é nível 2, hoje nenhuma correção chega ao nível 1: a publicação
 * automática depende de uma decisão humana futura sobre essa regra.
 */
export function classifyFix(files: DiffFile[], opts: { politicaSha?: string } = {}): { level: Level; reason: string } {
  if (!files.length) return { level: 3, reason: "nenhuma alteração de código" };
  if (opts.politicaSha !== undefined && opts.politicaSha !== POLITICA_SHA) return { level: 3, reason: "classificação feita com outra versão da política de segurança" };
  let maior = 1;
  let porque = "";
  for (const f of files) {
    const z = zonaDoCaminho(f.path);
    if (z.acao === "recusar") return { level: 3, reason: `área protegida pela política: ${z.motivo} (${f.path})` };
    if (/^supabase\/migrations\//.test(f.path) && SQL_DESTRUTIVO.test(f.patch ?? "")) return { level: 3, reason: `alteração destrutiva no banco (${f.path})` };
    if (/^supabase\/migrations\//.test(f.path) && SQL_PERMISSAO.test(f.patch ?? "")) return { level: 3, reason: `migração mexe em permissões ou rotinas (${f.path})` };
    if (z.nome === "sensivel") return { level: 3, reason: `${z.motivo} (${f.path})` };
    const n = Number.isInteger(f.nivel) && (f.nivel as number) >= 1 && (f.nivel as number) <= 3 ? (f.nivel as number) : 3;
    if (f.nivel === undefined) return { level: 3, reason: `sem análise do validador (${f.path}): proteção por padrão` };
    const base = Math.max(n, z.nivel ?? 3);
    if (base > maior) { maior = base; porque = `${f.motivos?.[0] ?? z.motivo} (${f.path})`; }
  }
  if (maior === 3) return { level: 3, reason: porque };
  const lines = files.reduce((n, f) => n + f.added + f.removed, 0);
  if (files.some((f) => /^supabase\/migrations\//.test(f.path))) return { level: 2, reason: "inclui migração de banco" };
  const testsRemoved = files.filter((f) => /^tests\//.test(f.path)).reduce((n, f) => n + f.removed - f.added, 0);
  if (testsRemoved > 0) return { level: 2, reason: "remove linhas de teste" };
  if (maior === 2) return { level: 2, reason: porque };
  if (!files.some((f) => /^tests\//.test(f.path))) return { level: 2, reason: "sem teste novo para a falha" };
  if (files.length > 5) return { level: 2, reason: `${files.length} arquivos alterados` };
  if (lines > 200) return { level: 2, reason: `${lines} linhas alteradas` };
  return { level: 1, reason: `${files.length} arquivo(s), ${lines} linhas, com teste, só em áreas de nível 1 da política` };
}

/** O nível final é o maior entre o do incidente e o da correção. */
export const maxLevel = (a: Level, b: Level): Level => (Math.max(a, b) as Level);

export const SEVERITY_LEVEL: Record<Severity, Level> = { baixa: 1, media: 2, alta: 2, critica: 3 };

/** Status de uma checagem a partir de um valor e limites. */
export function grade(value: number, warnAt: number, failAt: number, higherIsWorse = true): "ok" | "warn" | "fail" {
  const v = higherIsWorse ? value : -value, w = higherIsWorse ? warnAt : -warnAt, f = higherIsWorse ? failAt : -failAt;
  return v >= f ? "fail" : v >= w ? "warn" : "ok";
}

/** Corta logs antes de mandar para a IA (economia de tokens). */
export function clip(lines: string[], maxLines = 20, maxChars = 500): string[] {
  return lines.slice(0, maxLines).map((l) => sanitize(l, maxChars));
}
