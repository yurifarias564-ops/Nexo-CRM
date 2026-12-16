import "server-only";
import { logError } from "@/lib/ops/errors";
import type { SupabaseClient } from "@supabase/supabase-js";
import { supabaseAdmin } from "@/lib/supabase/admin";
import type { NormalizedMessage } from "@/lib/whatsapp/types";
import { defaultModel, runWithTools } from "./llm";
import { apiKeyFor } from "./agent";
import {
  canMove, parseReaderResult, readerWithDefaults, SITUATIONS,
  type ReaderResult, type ReaderSettings, type Situation, type StageLite,
} from "./reader-shared";

// Leitura automática: a cada mensagem a conversa fica "para ler" depois de X minutos sem interação.
// Indicação é marcada na hora; anúncio é marcado quando o lead chega.

const MAX_MESSAGES = 600;
const MAX_CHARS = 60_000;
const strip = (s: string) => s.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
const REFERRAL = /indic/;

export async function loadReader(orgId: string): Promise<ReaderSettings> {
  const { data } = await supabaseAdmin().from("ai_reader_settings").select("enabled, provider, model, idle_minutes, rules").eq("organization_id", orgId).maybeSingle();
  return readerWithDefaults(data);
}

// ---------------------------------------------------------------------------------------------
// Prompt
// ---------------------------------------------------------------------------------------------

export function readerPrompt(orgName: string, notes: string): string {
  return `Você é um analista comercial. Lê a conversa de WhatsApp entre a loja "${orgName}" e um cliente (lead) e classifica em que ponto do funil de vendas o lead está AGORA. Você não conversa com ninguém: só devolve um JSON.

## COMO LER
- A conversa está em ordem cronológica. "CLIENTE" é o lead; "LOJA" é vendedor, robô ou automação da loja.
- Vale o ESTADO ATUAL: a situação mais recente que está clara na conversa. Ex.: ficha negada em um banco e depois aprovada em outro = ficha_aprovada. Negociou e depois disse que comprou em outro lugar = perdido.
- Use só o que está escrito. Não invente nem deduza além do texto. Na dúvida, "nenhuma" com confiança baixa.
- Mensagens automáticas da loja (boas-vindas, menu, "em que posso ajudar") não contam como negociação.
- [áudio], [imagem] e [documento] sem texto não provam nada sozinhos; use o que vem antes e depois.

## SITUAÇÕES (escolha UMA)
- "venda": a compra foi FECHADA — cliente pagou ou deu sinal, assinou contrato, retirou/recebeu o produto, ou loja e cliente confirmam o fechamento. Só intenção ("vou fechar amanhã", "quero essa") NÃO é venda: é "negociacao".
- "ficha_aprovada": a loja ou o banco informou que o crédito/financiamento/cadastro foi APROVADO e a venda ainda não foi confirmada.
- "ficha_negada": o crédito/financiamento foi NEGADO, reprovado ou recusado, e não há aprovação depois.
- "negociacao": negociação real em andamento — valor, entrada, parcelas, simulação, proposta, avaliação de usado na troca, desconto, envio de documentos para fazer a ficha, ou visita marcada para fechar.
- "perdido": o cliente desistiu — comprou em outro lugar, não tem mais interesse, pediu para não ser mais contatado, ou disse que não tem condição e encerrou. Ficar sem responder NÃO é perdido.
- "nenhuma": só saudação, curiosidade, dúvidas iniciais sobre produto, ou não dá para saber.

## INDICAÇÃO
"indicacao": true SOMENTE se o cliente disser que chegou por indicação de alguém (amigo, parente, outro cliente, vendedor) OU se a loja perguntar se foi indicação e o cliente confirmar. "Vi no Instagram", "vi o anúncio", "passei na frente" = false.
${notes.trim() ? `\n## INSTRUÇÕES DA LOJA (valem mais que as regras gerais acima quando falarem do mesmo assunto)\n${notes.trim()}\n` : ""}
## RESPOSTA
Responda SOMENTE com este JSON, sem nenhum texto antes ou depois:
{"situacao": "venda" | "ficha_aprovada" | "ficha_negada" | "negociacao" | "perdido" | "nenhuma", "indicacao": true | false, "motivo": "1 frase em português citando o fato da conversa que decidiu (sem CPF, sem dados pessoais)", "confianca": 0 a 100}`;
}

interface Msg { direction: "in" | "out"; type: string; body: string | null; transcript: string | null; deleted_at: string | null; sent_at: string }

function transcript(msgs: Msg[], tz: string): string {
  const fmt = new Intl.DateTimeFormat("pt-BR", { timeZone: tz, day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  const lines = msgs.filter((m) => !m.deleted_at).map((m) => {
    const text = (m.transcript ? `[áudio] ${m.transcript}` : m.body?.trim()) || `[${m.type === "image" ? "imagem" : m.type === "audio" ? "áudio" : m.type === "document" ? "documento" : m.type}]`;
    return `[${fmt.format(new Date(m.sent_at))}] ${m.direction === "in" ? "CLIENTE" : "LOJA"}: ${text.replace(/\s+/g, " ").slice(0, 1500)}`;
  });
  let total = lines.reduce((n, l) => n + l.length + 1, 0);
  if (total <= MAX_CHARS) return lines.join("\n");
  // Muito longa: mantém o começo (como o cliente chegou) e o máximo possível do fim
  const head = lines.slice(0, 25);
  const tail: string[] = [];
  total = head.reduce((n, l) => n + l.length + 1, 0) + 40;
  for (let i = lines.length - 1; i >= 25; i--) {
    if (total + lines[i]!.length + 1 > MAX_CHARS) break;
    total += lines[i]!.length + 1;
    tail.unshift(lines[i]!);
  }
  return [...head, "[... mensagens do meio omitidas ...]", ...tail].join("\n");
}

// ---------------------------------------------------------------------------------------------
// Tags
// ---------------------------------------------------------------------------------------------

async function addTag(db: SupabaseClient, orgId: string, leadId: string, name: string): Promise<boolean> {
  const tag = name.trim().slice(0, 40);
  if (!tag) return false;
  const esc = tag.replace(/[%_\\]/g, "\\$&");
  let { data: t } = await db.from("tags").select("id").eq("organization_id", orgId).ilike("name", esc).maybeSingle();
  if (!t) {
    const ins = await db.from("tags").insert({ organization_id: orgId, name: tag }).select("id").single();
    t = ins.data ?? (await db.from("tags").select("id").eq("organization_id", orgId).ilike("name", esc).maybeSingle()).data;
  }
  if (!t) return false;
  const { data: had } = await db.from("lead_tags").select("tag_id").eq("lead_id", leadId).eq("tag_id", t.id).maybeSingle();
  if (had) return false;
  await db.from("lead_tags").upsert({ lead_id: leadId, tag_id: t.id, organization_id: orgId }, { onConflict: "lead_id,tag_id", ignoreDuplicates: true });
  return true;
}

async function removeTag(db: SupabaseClient, orgId: string, leadId: string, name: string) {
  if (!name.trim()) return;
  const { data: t } = await db.from("tags").select("id").eq("organization_id", orgId).ilike("name", name.trim().replace(/[%_\\]/g, "\\$&")).maybeSingle();
  if (t) await db.from("lead_tags").delete().eq("lead_id", leadId).eq("tag_id", t.id);
}

// ---------------------------------------------------------------------------------------------
// Leitura de um lead
// ---------------------------------------------------------------------------------------------

export interface ReadOutcome { result: ReaderResult | null; moved: string | null; tags: string[]; skipped?: string }

/**
 * Lê TODAS as conversas do lead e aplica: tag de indicação, tag da situação e etapa.
 * mode "tags" = só indicação (usado na hora, sem esperar os 30 minutos).
 */
export async function readLead(orgId: string, leadId: string, mode: "full" | "tags" = "full", settings?: ReaderSettings): Promise<ReadOutcome> {
  const db = supabaseAdmin();
  const s = settings ?? (await loadReader(orgId));
  const model = s.model || defaultModel(s.provider);
  const key = await apiKeyFor(orgId, s.provider);
  if (!key) return { result: null, moved: null, tags: [], skipped: `Falta a chave da IA (${s.provider}). Cadastre em Agente de IA → Configuração.` };

  const [{ data: org }, { data: lead }, { data: convs }] = await Promise.all([
    db.from("organizations").select("name").eq("id", orgId).single(),
    db.from("leads").select("id, pipeline_id, stage_id, stage_changed_at, stages(id, name, kind, position), lead_tags(tags(name))").eq("id", leadId).eq("organization_id", orgId).maybeSingle(),
    db.from("conversations").select("id").eq("lead_id", leadId).eq("organization_id", orgId),
  ]);
  if (!lead) return { result: null, moved: null, tags: [], skipped: "lead não encontrado" };
  const convIds = (convs ?? []).map((c) => c.id as string);
  if (!convIds.length) return { result: null, moved: null, tags: [], skipped: "lead sem conversa" };

  const { data: rows } = await db.from("messages").select("direction, type, body, transcript, deleted_at, sent_at")
    .in("conversation_id", convIds).order("sent_at", { ascending: false }).limit(MAX_MESSAGES);
  const msgs = ((rows ?? []) as Msg[]).reverse();
  if (!msgs.some((m) => m.direction === "in")) return { result: null, moved: null, tags: [], skipped: "cliente ainda não escreveu" };

  type St = { id: string; name: string; kind: StageLite["kind"]; position: number };
  const cur = (Array.isArray(lead.stages) ? lead.stages[0] : lead.stages) as St | null;
  const tagNames = ((lead.lead_tags ?? []) as { tags: { name: string } | { name: string }[] | null }[])
    .map((x) => (Array.isArray(x.tags) ? x.tags[0]?.name : x.tags?.name)).filter(Boolean) as string[];
  const { data: agentRow } = await db.from("ai_agents").select("time_zone").eq("organization_id", orgId).maybeSingle();
  const tz = (agentRow?.time_zone as string | undefined) ?? "America/Sao_Paulo";

  const started = Date.now();
  let result: ReaderResult | null = null;
  try {
    const out = await runWithTools({
      provider: s.provider, model, apiKey: key, system: readerPrompt(org?.name ?? "", s.rules.notes),
      history: [{ role: "user", text: `Etapa atual no CRM: ${cur?.name ?? "—"}. Tags atuais: ${tagNames.join(", ") || "nenhuma"}.\n\nCONVERSA:\n${transcript(msgs, tz)}` }],
      tools: [], exec: async () => "", maxRounds: 1, maxTokens: 2048, think: false, deadline: Date.now() + 80_000,
    });
    result = parseReaderResult(out.text);
    if (!result) throw new Error(`resposta fora do formato: ${out.text.slice(0, 200)}`);
  } catch (e) {
    await db.from("ai_runs").insert({ organization_id: orgId, conversation_id: convIds[0], lead_id: leadId, provider: s.provider, model, status: "error", tools: [{ name: "leitura", args: { mode }, result: "" }], error: (e as Error).message?.slice(0, 1000), ms: Date.now() - started });
    throw e;
  }

  const added: string[] = [];
  let moved: string | null = null;
  const sure = result.confianca >= s.rules.min_confidence;

  if (result.indicacao && sure && s.rules.referral_tag && await addTag(db, orgId, leadId, s.rules.referral_tag)) added.push(s.rules.referral_tag);

  if (mode === "full" && sure && result.situacao !== "nenhuma") {
    const sit = result.situacao as Situation;
    const rule = s.rules.situations[sit];
    if (rule.tag && await addTag(db, orgId, leadId, rule.tag)) added.push(rule.tag);
    // Ficha aprovada e negada não ficam juntas
    if (sit === "ficha_aprovada") await removeTag(db, orgId, leadId, s.rules.situations.ficha_negada.tag);
    if (sit === "ficha_negada") await removeTag(db, orgId, leadId, s.rules.situations.ficha_aprovada.tag);

    if (rule.stage_id && cur) {
      // Etapa configurada → a do mesmo nome no funil do lead (a loja pode ter mais de um funil)
      const { data: stages } = await db.from("stages").select("id, name, kind, position, pipeline_id").eq("organization_id", orgId);
      const all = (stages ?? []) as (St & { pipeline_id: string })[];
      const conf = all.find((x) => x.id === rule.stage_id);
      const target = conf && (conf.pipeline_id === lead.pipeline_id ? conf : all.find((x) => x.pipeline_id === lead.pipeline_id && strip(x.name) === strip(conf.name)));
      const fichaIds = all.filter((x) => x.pipeline_id === lead.pipeline_id && [s.rules.situations.ficha_aprovada.stage_id, s.rules.situations.ficha_negada.stage_id]
        .some((id) => { const c = all.find((y) => y.id === id); return c && strip(c.name) === strip(x.name); })).map((x) => x.id);
      const inbound = msgs.some((m) => m.direction === "in" && new Date(m.sent_at) > new Date(lead.stage_changed_at as string));
      if (target && canMove(cur, target, { situation: sit, inboundSinceStageChange: inbound, fichaStageIds: fichaIds })) {
        const { data: top } = await db.from("leads").select("position").eq("stage_id", target.id).order("position").limit(1).maybeSingle();
        const { error } = await db.from("leads").update({ stage_id: target.id, position: (top?.position ?? 0) - 1024 }).eq("id", leadId);
        if (!error) moved = target.name;
      }
    }
  }

  const now = new Date().toISOString();
  await db.from("leads").update({ ai_reader_situation: result.situacao, ai_reader_reason: result.motivo || null, ai_reader_at: now }).eq("id", leadId);
  if (moved || added.length) {
    await db.from("activities").insert({
      organization_id: orgId, lead_id: leadId, actor_id: null, type: "ai_reader",
      payload: { situation: result.situacao, label: result.situacao === "nenhuma" ? null : SITUATIONS[result.situacao].label, reason: result.motivo, confidence: result.confianca, moved_to: moved, tags: added },
    });
  }
  await db.from("ai_runs").insert({ organization_id: orgId, conversation_id: convIds[0], lead_id: leadId, provider: s.provider, model, status: "ok", reply: JSON.stringify(result), tools: [{ name: "leitura", args: { mode }, result: [moved ? `etapa: ${moved}` : "", added.length ? `tags: ${added.join(", ")}` : ""].filter(Boolean).join(" · ") || "sem mudança" }], ms: Date.now() - started });
  return { result, moved, tags: added };
}

// ---------------------------------------------------------------------------------------------
// Gatilhos
// ---------------------------------------------------------------------------------------------

/** Lead veio de anúncio? (clique para o WhatsApp, link com UTM paga ou origem gravada no lead) */
function isAd(o: { source_type?: string | null; channel?: string | null; ad_id?: string | null; utm_medium?: string | null } | null, source: string | null): boolean {
  if (o && (o.source_type === "anuncio_whatsapp" || o.ad_id || o.channel === "meta_ads" || /cpc|ppc|paid|ads|ctwa/i.test(o.utm_medium ?? ""))) return true;
  return /an[uú]ncio|meta ads|facebook ads|google ads|tr[aá]fego pago/i.test(source ?? "");
}

/**
 * Depois de gravar mensagens: reagenda a leitura (X min sem interação), marca anúncio na chegada
 * e, se falarem de indicação, lê na hora só para a tag.
 */
export async function readerAfterIngest(channelId: string, messages: NormalizedMessage[]) {
  if (!messages.length) return;
  const db = supabaseAdmin();
  const { data: ch } = await db.from("whatsapp_channels").select("organization_id").eq("id", channelId).maybeSingle();
  if (!ch) return;
  const orgId = ch.organization_id as string;
  const s = await loadReader(orgId);
  if (!s.enabled) return;

  const { data: rows } = await db.from("messages").select("conversation_id, direction, conversations(lead_id)")
    .eq("channel_id", channelId).in("external_id", messages.map((m) => m.external_id).slice(0, 100));
  const convLead = new Map<string, string>();
  for (const r of rows ?? []) {
    const c = r.conversations as { lead_id: string | null } | { lead_id: string | null }[] | null;
    const lead = Array.isArray(c) ? c[0]?.lead_id : c?.lead_id;
    if (lead) convLead.set(r.conversation_id as string, lead);
  }
  if (!convLead.size) return;

  await db.from("conversations").update({ reader_due_at: new Date(Date.now() + s.idle_minutes * 60_000).toISOString() }).in("id", [...convLead.keys()]);

  const leads = [...new Set(convLead.values())];

  // Anúncio: na chegada do lead (origem gravada agora há pouco ou lead novo)
  if (s.rules.ad_tag) {
    const since = new Date(Date.now() - 15 * 60_000).toISOString();
    const [{ data: origins }, { data: fresh }] = await Promise.all([
      db.from("lead_origins").select("lead_id, source_type, channel, ad_id, utm_medium, created_at").in("lead_id", leads),
      db.from("leads").select("id, source, created_at").in("id", leads),
    ]);
    for (const l of fresh ?? []) {
      const o = (origins ?? []).find((x) => x.lead_id === l.id) ?? null;
      const recent = (o && o.created_at >= since) || l.created_at >= since;
      if (recent && isAd(o, l.source as string | null)) {
        if (await addTag(db, orgId, l.id as string, s.rules.ad_tag).catch(() => false)) {
          await db.from("activities").insert({ organization_id: orgId, lead_id: l.id, actor_id: null, type: "ai_reader", payload: { situation: "anuncio", label: "Veio do anúncio", reason: null, moved_to: null, tags: [s.rules.ad_tag] } });
        }
      }
    }
  }

  // Indicação: lê na hora quando a palavra aparece nas últimas mensagens (cliente ou vendedor perguntando)
  if (s.rules.referral_tag && messages.some((m) => m.direction === "in")) {
    for (const [conv, lead] of convLead) {
      const { data: last } = await db.from("messages").select("body, transcript").eq("conversation_id", conv).order("sent_at", { ascending: false }).limit(6);
      if (!(last ?? []).some((m) => REFERRAL.test(strip(`${m.body ?? ""} ${m.transcript ?? ""}`)))) continue;
      const { data: has } = await db.from("lead_tags").select("tag_id, tags!inner(name)").eq("lead_id", lead).ilike("tags.name", s.rules.referral_tag.replace(/[%_\\]/g, "\\$&")).limit(1);
      if (has?.length) continue;
      await readLead(orgId, lead, "tags", s).catch((e) => logError("leitura ia indicação", e));
    }
  }
}

/** Cron: lê as conversas que estão há X minutos sem interação. */
export async function processReaderDue(budgetMs = 50_000) {
  const db = supabaseAdmin();
  const until = Date.now() + budgetMs;
  const { data: due } = await db.from("conversations").select("id, organization_id, lead_id, reader_due_at")
    .not("reader_due_at", "is", null).lte("reader_due_at", new Date().toISOString()).order("reader_due_at").limit(25);
  let read = 0, failed = 0;
  const settings = new Map<string, ReaderSettings>();
  const doneLeads = new Set<string>();
  for (const c of due ?? []) {
    if (Date.now() > until - 15_000) break;
    // Reserva a conversa (outra execução não lê a mesma)
    const { data: claimed } = await db.from("conversations").update({ reader_due_at: null, reader_read_at: new Date().toISOString() })
      .eq("id", c.id).eq("reader_due_at", c.reader_due_at).select("id");
    if (!claimed?.length || !c.lead_id || doneLeads.has(c.lead_id)) continue;
    doneLeads.add(c.lead_id);
    let s = settings.get(c.organization_id);
    if (!s) { s = await loadReader(c.organization_id); settings.set(c.organization_id, s); }
    if (!s.enabled) continue;
    try { await readLead(c.organization_id, c.lead_id, "full", s); read++; } catch (e) { failed++; logError("leitura ia", e); }
  }
  return { due: due?.length ?? 0, read, failed };
}
