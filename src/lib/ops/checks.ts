import "server-only";
import { supabaseAdmin } from "@/lib/supabase/admin";
import { grade, sanitize, type Severity } from "./shared";
import { ensaioSoma } from "@/lib/ensaio/ensaio";
import { verifyOpsToken } from "./github";

// Checagens determinísticas: só consultas e regras, nenhuma chamada de IA.

export interface CheckOut {
  key: string;
  component: string;
  status: "ok" | "warn" | "fail";
  value?: number | null;
  detail: string;
  title: string;
  severity: Severity;
  ms?: number;
}

type Db = ReturnType<typeof supabaseAdmin>;
const ago = (min: number) => new Date(Date.now() - min * 60_000).toISOString();

async function count(q: PromiseLike<{ count: number | null; error: { message: string } | null }>): Promise<number> {
  const { count: n, error } = await q;
  if (error) throw new Error(error.message);
  return n ?? 0;
}

function out(key: string, component: string, title: string, status: CheckOut["status"], detail: string, value: number | null, sevWarn: Severity, sevFail: Severity): CheckOut {
  return { key, component, title, status, detail, value, severity: status === "fail" ? sevFail : sevWarn };
}

const CHECKS: Record<string, (db: Db) => Promise<CheckOut | CheckOut[]>> = {
  // Banco respondendo e rápido
  async "banco.latencia"(db) {
    const t = Date.now();
    const { error } = await db.from("ops_settings").select("id").limit(1);
    const ms = Date.now() - t;
    if (error) return out("banco.latencia", "Banco de dados", "Banco de dados não responde", "fail", sanitize(error.message), null, "alta", "critica");
    return out("banco.latencia", "Banco de dados", "Banco de dados lento", grade(ms, 800, 3000), `${ms} ms para uma consulta simples`, ms, "media", "alta");
  },

  // Crons do pg_cron e respostas HTTP reais das rotas (disponibilidade do backend)
  async "cron.saude"(db) {
    const { data, error } = await db.rpc("ops_cron_health", { p_minutes: 15 });
    if (error) return out("cron.saude", "Processos em segundo plano", "Não foi possível ler a saúde dos crons", "warn", sanitize(error.message), null, "media", "media");
    const rows = (data ?? []) as { jobname: string; runs: number; failed: number; http_total: number; http_bad: number; http_errors: string | null }[];
    const res: CheckOut[] = [];
    const perMinute = ["nexo-whatsapp-watch", "nexo-scheduled-messages", "nexo-broadcasts", "nexo-ig-posts", "nexo-ai-reader"];
    for (const r of rows) {
      const stopped = perMinute.includes(r.jobname) && Number(r.runs) === 0;
      const st = stopped || Number(r.failed) > 0 ? "fail" : "ok";
      res.push(out(`cron.${r.jobname}`, "Processos em segundo plano", `Cron ${r.jobname} ${stopped ? "parado" : "falhando"}`, st,
        stopped ? "nenhuma execução nos últimos 15 minutos" : `${r.failed} de ${r.runs} execuções falharam em 15 min`, Number(r.failed), "alta", "alta"));
    }
    const h = rows[0];
    if (h) {
      const total = Number(h.http_total), bad = Number(h.http_bad);
      const rate = total ? bad / total : 0;
      const st = total > 5 && rate >= 0.9 ? "fail" : bad > 0 ? (rate >= 0.2 ? "fail" : "warn") : "ok";
      res.push(out("backend.disponibilidade", "Backend (Vercel)", total > 5 && rate >= 0.9 ? "Backend fora do ar para os crons" : "Rotas automáticas respondendo com erro", st,
        `${bad} de ${total} chamadas com erro em 15 min${h.http_errors ? ` (${h.http_errors})` : ""}`, bad, "media", total > 5 && rate >= 0.9 ? "critica" : "alta"));
    }
    return res;
  },

  // Canais de WhatsApp/Instagram conectados e sem erro
  async "canais"(db) {
    const { data, error } = await db.from("whatsapp_channels").select("id, name, provider, status, last_error, needs_qr, ig_token_expires_at");
    if (error) throw new Error(error.message);
    return (data ?? []).map((c) => {
      const key = `canal.${c.id}`;
      const name = `${c.name} (${c.provider})`;
      if (c.status !== "connected") return out(key, "Integração WhatsApp", `Canal ${name} ${c.needs_qr ? "precisa ler o QR de novo" : "desconectado"}`, "fail", sanitize(c.last_error ?? `status ${c.status}`), null, "alta", "alta");
      const expSoon = c.ig_token_expires_at && new Date(c.ig_token_expires_at).getTime() < Date.now() + 5 * 864e5;
      if (c.last_error || expSoon) return out(key, "Integração WhatsApp", `Canal ${name} com erro`, "warn", sanitize(c.last_error ?? "token do Instagram vence em menos de 5 dias"), null, "media", "alta");
      return out(key, "Integração WhatsApp", `Canal ${name}`, "ok", "conectado", null, "baixa", "baixa");
    });
  },

  // Webhooks: canal conectado que parou de receber mensagens fora do normal
  async "webhooks.entrada"(db) {
    const { data, error } = await db.rpc("ops_channel_traffic");
    if (error) throw new Error(error.message);
    const hour = Number(new Intl.DateTimeFormat("pt-BR", { timeZone: "America/Sao_Paulo", hour: "numeric", hourCycle: "h23" }).format(new Date()));
    const business = hour >= 9 && hour <= 20;
    return ((data ?? []) as { channel_id: string; name: string; provider: string; inbound_6h: number; inbound_avg_6h: number }[]).map((c) => {
      const avg = Number(c.inbound_avg_6h), now = Number(c.inbound_6h);
      const silent = business && avg >= 10 && now === 0;
      const low = business && avg >= 20 && now < avg * 0.15;
      return out(`webhook.entrada.${c.channel_id}`, "Webhooks", `Canal ${c.name} parou de receber mensagens`, silent ? "fail" : low ? "warn" : "ok",
        `${now} mensagens recebidas nas últimas 6 h (média de ${avg} a cada 6 h)`, now, "media", "alta");
    });
  },

  // Envio de mensagens
  async "mensagens.envio"(db) {
    const [failed, total, stuck] = await Promise.all([
      count(db.from("messages").select("id", { count: "exact", head: true }).eq("direction", "out").eq("status", "failed").gte("sent_at", ago(60))),
      count(db.from("messages").select("id", { count: "exact", head: true }).eq("direction", "out").gte("sent_at", ago(60))),
      count(db.from("messages").select("id", { count: "exact", head: true }).eq("direction", "out").eq("status", "pending").lt("sent_at", ago(10)).gte("sent_at", ago(24 * 60))),
    ]);
    const rate = total ? failed / total : 0;
    return [
      out("mensagens.falhas", "Envio de mensagens", "Mensagens falhando no envio", failed >= 5 && rate >= 0.3 ? "fail" : failed >= 3 ? "warn" : "ok", `${failed} de ${total} envios falharam na última hora`, failed, "media", "alta"),
      out("mensagens.presas", "Envio de mensagens", "Mensagens presas em envio", grade(stuck, 1, 10), `${stuck} mensagens pendentes há mais de 10 min`, stuck, "media", "alta"),
    ];
  },

  // Filas: agendadas, disparos, automações, leitura da IA
  async "filas"(db) {
    const [schedLate, schedFailed, bcastStuck, evtBacklog, runsLate, readerLate] = await Promise.all([
      count(db.from("scheduled_messages").select("id", { count: "exact", head: true }).eq("status", "pending").lt("send_at", ago(10))),
      count(db.from("scheduled_messages").select("id", { count: "exact", head: true }).eq("status", "failed").gte("send_at", ago(24 * 60))),
      count(db.from("broadcasts").select("id", { count: "exact", head: true }).eq("status", "sending").lt("next_send_at", ago(15))),
      count(db.from("automation_events").select("id", { count: "exact", head: true }).is("processed_at", null).lt("created_at", ago(10))),
      count(db.from("automation_runs").select("id", { count: "exact", head: true }).eq("status", "waiting").lt("resume_at", ago(20))),
      count(db.from("conversations").select("id", { count: "exact", head: true }).not("reader_due_at", "is", null).lt("reader_due_at", ago(15))),
    ]);
    return [
      out("fila.agendadas", "Mensagens agendadas", "Mensagens agendadas atrasadas", grade(schedLate, 1, 5), `${schedLate} pendentes há mais de 10 min do horário`, schedLate, "media", "alta"),
      out("fila.agendadas_falhas", "Mensagens agendadas", "Mensagens agendadas falhando", grade(schedFailed, 1, 5), `${schedFailed} falharam nas últimas 24 h`, schedFailed, "baixa", "media"),
      out("fila.disparos", "Disparos", "Disparo travado", grade(bcastStuck, 1, 1), `${bcastStuck} disparos em andamento sem avançar há 15 min`, bcastStuck, "alta", "alta"),
      out("fila.automacoes", "Automações", "Automações acumulando sem processar", grade(evtBacklog, 1, 50), `${evtBacklog} acontecimentos esperando há mais de 10 min`, evtBacklog, "media", "alta"),
      out("fila.automacoes_espera", "Automações", "Automações com espera vencida", grade(runsLate, 1, 20), `${runsLate} automações deveriam ter continuado há mais de 20 min`, runsLate, "media", "alta"),
      out("fila.leitura_ia", "Leitura de conversas (IA)", "Leitura da IA atrasada", grade(readerLate, 1, 20), `${readerLate} conversas esperando leitura há mais de 15 min`, readerLate, "baixa", "media"),
    ];
  },

  // Erros por área (execuções que gravam status)
  async "execucoes"(db) {
    const [autoErr, aiErr, aiTotal, repFailed, repStuck, metaErr, igErr, dispFailed, dispTotal] = await Promise.all([
      count(db.from("automation_runs").select("id", { count: "exact", head: true }).eq("status", "failed").gte("updated_at", ago(60))),
      count(db.from("ai_runs").select("id", { count: "exact", head: true }).eq("status", "error").gte("created_at", ago(60))),
      count(db.from("ai_runs").select("id", { count: "exact", head: true }).gte("created_at", ago(60))),
      count(db.from("report_runs").select("id", { count: "exact", head: true }).eq("status", "failed").gte("created_at", ago(24 * 60))),
      count(db.from("report_runs").select("id", { count: "exact", head: true }).eq("status", "generating").lt("started_at", ago(30))),
      count(db.from("meta_events").select("id", { count: "exact", head: true }).neq("status", "sent").not("error", "is", null).gte("created_at", ago(24 * 60))),
      count(db.from("ig_flows").select("id", { count: "exact", head: true }).not("post_error", "is", null).gte("updated_at", ago(24 * 60))),
      count(db.from("broadcast_recipients").select("id", { count: "exact", head: true }).eq("status", "failed").gte("claimed_at", ago(24 * 60))),
      count(db.from("broadcast_recipients").select("id", { count: "exact", head: true }).in("status", ["sent", "failed"]).gte("claimed_at", ago(24 * 60))),
    ]);
    const aiRate = aiTotal ? aiErr / aiTotal : 0;
    const dRate = dispTotal ? dispFailed / dispTotal : 0;
    return [
      out("exec.automacoes", "Automações", "Automações falhando", grade(autoErr, 3, 20), `${autoErr} execuções falharam na última hora`, autoErr, "media", "alta"),
      out("exec.ia", "Agente de IA", "Agente de IA com erros", aiErr >= 10 && aiRate >= 0.5 ? "fail" : aiErr >= 3 && aiRate >= 0.2 ? "warn" : "ok", `${aiErr} de ${aiTotal} execuções da IA com erro na última hora`, aiErr, "media", "alta"),
      out("exec.relatorios", "Relatórios", "Relatórios falhando", repStuck > 0 ? "fail" : grade(repFailed, 1, 3), `${repFailed} falharam em 24 h; ${repStuck} gerando há mais de 30 min`, repFailed + repStuck, "baixa", "media"),
      out("exec.meta_ads", "Meta Ads", "Eventos do Meta Ads falhando", grade(metaErr, 5, 30), `${metaErr} eventos com erro em 24 h`, metaErr, "baixa", "media"),
      out("exec.instagram_posts", "Instagram", "Publicações do Instagram com erro", grade(igErr, 1, 3), `${igErr} publicações com erro em 24 h`, igErr, "media", "media"),
      out("exec.disparos", "Disparos", "Disparos com muitas falhas", dispFailed >= 10 && dRate >= 0.3 ? "warn" : "ok", `${dispFailed} de ${dispTotal} destinatários falharam em 24 h`, dispFailed, "media", "media"),
    ];
  },

  // Esquema da Central: o código novo precisa das colunas da migração 20261216000200.
  // Se o código for publicado antes da migração, isto vira ocorrência e alerta (em vez de falha calada).
  async "esquema"(db) {
    const [a, b] = await Promise.all([
      db.from("ops_investigations").select("tested_sha, gh_run_id, task, publish_status, rollback_status, ensaio").limit(1),
      db.from("ops_settings").select("rehearsal_until").limit(1),
    ]);
    const err = a.error?.message ?? b.error?.message;
    return out("ops.esquema", "Central de Autonomia", "Migração da Central pendente (colunas ausentes)", err ? "fail" : "ok",
      err ? `Aplique a migração 20261216000200_ops_seguranca.sql: ${sanitize(err, 300)}` : "colunas da migração presentes", null, "alta", "alta");
  },

  // Permissões reais do OPS_GITHUB_TOKEN (no máximo 1x por hora): só Actions; nada de código, PR, administração ou segredos.
  async "github.token"() {
    const r = await verifyOpsToken();
    if (!r) return out("github.token", "Central de Autonomia", "Token do GitHub da Central", "ok", "não configurado (agente desligado)", null, "media", "critica");
    return out("github.token", "Central de Autonomia", "Token do GitHub da Central com permissões erradas", r.ok ? "ok" : "fail",
      r.ok ? "só dispara workflows (verificado)" : sanitize(r.problems.join("; "), 500), null, "alta", "critica");
  },

  // Ensaio controlado: só roda enquanto o dono tiver iniciado um ensaio (função isolada, sem uso no CRM)
  async "ensaio"(db) {
    const { data } = await db.from("ops_settings").select("rehearsal_until").eq("id", true).maybeSingle();
    if (!data?.rehearsal_until || new Date(data.rehearsal_until).getTime() < Date.now()) return [];
    const got = ensaioSoma(2, 3);
    return out("ensaio.soma", "Ensaio da Central", "Ensaio: função de soma isolada com defeito", got === 5 ? "ok" : "fail",
      `ensaioSoma(2, 3) devolveu ${got}, esperado 5 (src/lib/ensaio/ensaio.ts — sem uso nas telas)`, got, "media", "media");
  },

  // Kanban, distribuição e isolamento entre empresas
  async "integridade"(db) {
    const { data, error } = await db.rpc("ops_integrity");
    if (error) throw new Error(error.message);
    const d = (data ?? {}) as Record<string, number>;
    const cross = Number(d.lead_cross_org ?? 0) + Number(d.conv_cross_org ?? 0);
    return [
      out("integridade.empresas", "Segurança dos dados", "Dados misturados entre empresas", cross > 0 ? "fail" : "ok", `${cross} registros ligados a outra empresa`, cross, "critica", "critica"),
      out("integridade.kanban", "Kanban", "Leads em etapa de outro funil", grade(Number(d.lead_stage_mismatch ?? 0), 1, 10), `${d.lead_stage_mismatch ?? 0} leads com etapa de outro funil`, Number(d.lead_stage_mismatch ?? 0), "media", "alta"),
      out("integridade.distribuicao", "Distribuição de leads", "Leads novos sem responsável", grade(Number(d.unassigned_recent ?? 0), 3, 15), `${d.unassigned_recent ?? 0} leads das últimas 2 h sem vendedor em empresas que distribuem`, Number(d.unassigned_recent ?? 0), "media", "alta"),
    ];
  },
};

/** Roda todas as checagens (cada uma isolada: uma falha não derruba as outras). */
export async function runChecks(): Promise<CheckOut[]> {
  const db = supabaseAdmin();
  const results = await Promise.all(Object.entries(CHECKS).map(async ([name, fn]) => {
    const t = Date.now();
    try {
      const r = await Promise.race([fn(db), new Promise<never>((_, rej) => setTimeout(() => rej(new Error("checagem passou de 15 s")), 15_000))]);
      return (Array.isArray(r) ? r : [r]).map((x) => ({ ...x, ms: x.ms ?? Date.now() - t }));
    } catch (e) {
      return [out(`checagem.${name}`, "Monitoramento", `A checagem "${name}" não rodou`, "warn", sanitize((e as Error).message), null, "media", "media")];
    }
  }));
  return results.flat();
}

/** Erros capturados no código nos últimos minutos, agrupados por assinatura. */
export async function errorGroups(sinceMin: number): Promise<{ fingerprint: string; source: string; message: string; n: number; synthetic: boolean }[]> {
  const { data, error } = await supabaseAdmin().from("ops_errors").select("fingerprint, source, message, synthetic").gte("at", ago(sinceMin)).order("at", { ascending: false }).limit(2000);
  if (error) throw new Error(error.message);
  const map = new Map<string, { fingerprint: string; source: string; message: string; n: number; synthetic: boolean }>();
  for (const r of data ?? []) {
    const g = map.get(r.fingerprint);
    if (g) g.n++;
    else map.set(r.fingerprint, { fingerprint: r.fingerprint, source: r.source, message: r.message, n: 1, synthetic: r.synthetic });
  }
  return [...map.values()];
}
