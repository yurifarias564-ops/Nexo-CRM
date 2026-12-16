import { createHash } from "node:crypto";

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

/** Áreas em que a IA nunca mexe sem o dono aprovar (e onde ela não pode mexer na própria segurança). */
const PROTECTED: { re: RegExp; why: string }[] = [
  { re: /^src\/lib\/(payments|platform)\//, why: "pagamentos/faturamento" },
  { re: /^src\/lib\/(asaas|pix)\.ts$/, why: "pagamentos/faturamento" },
  { re: /^src\/app\/api\/(billing|pix|platform)\//, why: "pagamentos/faturamento" },
  { re: /^src\/app\/api\/webhooks\/asaas/, why: "pagamentos/faturamento" },
  { re: /^src\/lib\/(auth|access|env|cron)\.ts$/, why: "autenticação, permissões ou credenciais" },
  { re: /^src\/lib\/supabase\//, why: "autenticação, permissões ou credenciais" },
  { re: /^src\/app\/api\/auth\//, why: "autenticação, permissões ou credenciais" },
  { re: /^src\/(lib|app\/api)\/ops\//, why: "mecanismos de segurança da própria autonomia" },
  { re: /^src\/app\/api\/cron\/ops-/, why: "mecanismos de segurança da própria autonomia" },
  { re: /^\.github\//, why: "mecanismos de segurança da própria autonomia" },
  { re: /^(vercel\.json|next\.config\.ts|package\.json|package-lock\.json)$/, why: "infraestrutura" },
];
const DESTRUCTIVE_SQL = /\b(drop\s+(table|column|schema|function|policy|index|type)|truncate|delete\s+from|alter\s+table[\s\S]*?\bdrop\b|disable\s+row\s+level\s+security|grant\s+all)\b/i;

export interface DiffFile { path: string; added: number; removed: number; patch?: string }

/** Nível da correção decidido pelo que ela muda — não pelo que a IA diz. */
export function classifyFix(files: DiffFile[]): { level: Level; reason: string } {
  if (!files.length) return { level: 3, reason: "nenhuma alteração de código" };
  for (const f of files) {
    if (/^supabase\/migrations\//.test(f.path) && DESTRUCTIVE_SQL.test(f.patch ?? "")) return { level: 3, reason: `alteração destrutiva no banco (${f.path})` };
    const p = PROTECTED.find((x) => x.re.test(f.path));
    if (p) return { level: 3, reason: `mexe em ${p.why} (${f.path})` };
  }
  const lines = files.reduce((n, f) => n + f.added + f.removed, 0);
  if (files.some((f) => /^supabase\/migrations\//.test(f.path))) return { level: 2, reason: "inclui migração de banco" };
  const testsRemoved = files.filter((f) => /^tests\//.test(f.path)).reduce((n, f) => n + f.removed - f.added, 0);
  if (testsRemoved > 0) return { level: 2, reason: "remove linhas de teste" };
  if (!files.some((f) => /^tests\//.test(f.path))) return { level: 2, reason: "sem teste novo para a falha" };
  if (files.length > 5) return { level: 2, reason: `${files.length} arquivos alterados` };
  if (lines > 200) return { level: 2, reason: `${lines} linhas alteradas` };
  return { level: 1, reason: `${files.length} arquivo(s), ${lines} linhas, com teste, fora de áreas protegidas` };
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
