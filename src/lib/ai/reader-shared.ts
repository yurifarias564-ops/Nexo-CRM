import { z } from "zod";

// Leitura automática de conversas: a IA lê todas as conversas do lead, descobre em que ponto
// do funil ele está, coloca a tag e move para a etapa certa. Usado na tela e no servidor.

export const SITUATIONS = {
  negociacao: { label: "Em negociação", tag: "Em negociação", hint: "Valor, entrada, parcelas, simulação, proposta, troca, documentos para a ficha." },
  ficha_aprovada: { label: "Ficha aprovada", tag: "Ficha aprovada", hint: "Banco ou loja aprovou o crédito/financiamento." },
  ficha_negada: { label: "Ficha negada", tag: "Ficha negada", hint: "Crédito/financiamento negado, sem aprovação depois." },
  venda: { label: "Venda feita", tag: "Venda feita", hint: "Pagou, deu sinal, assinou ou retirou — compra fechada." },
  perdido: { label: "Lead perdido", tag: "Perdido", hint: "Desistiu, comprou em outro lugar ou pediu para parar." },
} as const;
export type Situation = keyof typeof SITUATIONS;
export const SITUATION_IDS = Object.keys(SITUATIONS) as Situation[];

const tag = z.string().trim().max(40);
const SituationRule = z.object({ stage_id: z.string().uuid().nullable(), tag });

export const ReaderRules = z.object({
  ad_tag: tag,
  referral_tag: tag,
  min_confidence: z.number().int().min(50).max(95),
  notes: z.string().max(3000),
  situations: z.object(Object.fromEntries(SITUATION_IDS.map((s) => [s, SituationRule])) as Record<Situation, typeof SituationRule>),
});
export type ReaderRules = z.infer<typeof ReaderRules>;

export const ReaderSettings = z.object({
  enabled: z.boolean(),
  provider: z.enum(["gemini", "groq", "claude"]),
  model: z.string().max(80).nullable(),
  idle_minutes: z.number().int().min(5).max(1440),
  rules: ReaderRules,
});
export type ReaderSettings = z.infer<typeof ReaderSettings>;

export const DEFAULT_READER_RULES: ReaderRules = {
  ad_tag: "Anúncio",
  referral_tag: "Indicação",
  min_confidence: 70,
  notes: "",
  situations: Object.fromEntries(SITUATION_IDS.map((s) => [s, { stage_id: null, tag: SITUATIONS[s].tag }])) as ReaderRules["situations"],
};

export const DEFAULT_READER: ReaderSettings = { enabled: false, provider: "gemini", model: null, idle_minutes: 30, rules: DEFAULT_READER_RULES };

/** Junta o salvo com o padrão (campos novos ganham o valor padrão). */
export function readerWithDefaults(raw: unknown): ReaderSettings {
  const o = (raw && typeof raw === "object" ? raw : {}) as Partial<ReaderSettings>;
  const r = (o.rules && typeof o.rules === "object" ? o.rules : {}) as Partial<ReaderRules>;
  const sits = { ...DEFAULT_READER_RULES.situations };
  for (const s of SITUATION_IDS) {
    const v = (r.situations as Partial<ReaderRules["situations"]> | undefined)?.[s];
    if (v) sits[s] = { stage_id: v.stage_id ?? null, tag: typeof v.tag === "string" ? v.tag : SITUATIONS[s].tag };
  }
  return {
    enabled: Boolean(o.enabled),
    provider: o.provider === "groq" || o.provider === "claude" ? o.provider : "gemini",
    model: o.model ?? null,
    idle_minutes: Number.isFinite(o.idle_minutes) ? Number(o.idle_minutes) : 30,
    rules: { ...DEFAULT_READER_RULES, ...r, situations: sits },
  };
}

/** Sugere a etapa de cada situação pelo nome/tipo das etapas do funil (primeira configuração). */
export function guessStages(stages: { id: string; name: string; kind: string }[]): Record<Situation, string | null> {
  const n = (s: string) => s.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
  const find = (re: RegExp, kind?: string) => stages.find((s) => re.test(n(s.name)) && (!kind || s.kind === kind))?.id ?? null;
  return {
    negociacao: find(/negocia/),
    ficha_aprovada: find(/aprovad/),
    ficha_negada: find(/negad|reprovad|recusad/),
    venda: find(/venda|vendid|ganh|fechad/, "won") ?? stages.find((s) => s.kind === "won")?.id ?? null,
    perdido: find(/perdid/, "lost") ?? stages.find((s) => s.kind === "lost")?.id ?? null,
  };
}

export interface StageLite { id: string; kind: "open" | "won" | "lost"; position: number }

/**
 * Pode mover o lead da etapa atual para a etapa da situação?
 * - Venda feita (ganho) nunca sai.
 * - Perdido só volta se o cliente escreveu de novo depois de ir para perdido.
 * - Entre etapas abertas só anda para frente (exceto trocar entre ficha aprovada e negada).
 */
export function canMove(current: StageLite, target: StageLite, opts: { situation: Situation; inboundSinceStageChange: boolean; fichaStageIds: string[] }): boolean {
  if (current.id === target.id) return false;
  if (current.kind === "won") return false;
  if (current.kind === "lost") return opts.inboundSinceStageChange && opts.situation !== "perdido";
  if (target.kind !== "open") return true;
  if (target.position > current.position) return true;
  return opts.fichaStageIds.includes(current.id) && opts.fichaStageIds.includes(target.id);
}

export interface ReaderResult { situacao: Situation | "nenhuma"; indicacao: boolean; motivo: string; confianca: number }

/** Lê o JSON que a IA devolveu (tolerante a texto ou ```json em volta). */
export function parseReaderResult(text: string): ReaderResult | null {
  const m = text.match(/\{[\s\S]*\}/);
  if (!m) return null;
  let o: Record<string, unknown>;
  try { o = JSON.parse(m[0]) as Record<string, unknown>; } catch { return null; }
  const s = String(o.situacao ?? "").trim().toLowerCase();
  const situacao = (SITUATION_IDS as string[]).includes(s) ? (s as Situation) : "nenhuma";
  const c = Number(o.confianca);
  return {
    situacao,
    indicacao: o.indicacao === true || o.indicacao === "true",
    motivo: String(o.motivo ?? "").replace(/\d{3}\.?\d{3}\.?\d{3}-?\d{2}/g, "***").slice(0, 400),
    confianca: Number.isFinite(c) ? Math.max(0, Math.min(100, Math.round(c))) : 0,
  };
}
