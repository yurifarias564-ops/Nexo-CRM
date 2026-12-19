import "server-only";
import { supabaseAdmin } from "@/lib/supabase/admin";
import { logError } from "./errors";
import { runMonitor } from "./monitor";
import { errorGroups } from "./checks";
import { opsSettings, sendAlert } from "./alerts";
import { githubConfigured } from "./github";
import { startInvestigation } from "./investigate";
import { sanitize } from "./shared";

// Varredura profunda a cada 5 horas. Cada etapa grava o progresso: se a execução cair,
// a próxima chamada (do cron de 5 min) continua de onde parou. Só uma varredura roda por vez.

type Report = Record<string, unknown>;
const STEPS = ["checagens", "erros", "comparacao", "recorrentes", "memoria", "investigacoes", "relatorio"] as const;
const STALE_MS = 10 * 60_000;

async function since(table: string, col: string, fromMs: number, toMs: number, eq?: [string, string]) {
  let q = supabaseAdmin().from(table).select("*", { count: "exact", head: true }).gte(col, new Date(fromMs).toISOString()).lt(col, new Date(toMs).toISOString());
  if (eq) q = q.eq(eq[0], eq[1]);
  const { count, error } = await q;
  if (error) throw new Error(error.message);
  return count ?? 0;
}

const STEP_FN: Record<(typeof STEPS)[number], (r: Report) => Promise<Report>> = {
  // 1. Verifica serviços e componentes (sem alerta duplicado: o monitor já avisa)
  async checagens() {
    const m = await runMonitor({ alert: false });
    const { data } = await supabaseAdmin().from("ops_checks").select("check_key, component, status, detail").gte("ran_at", new Date(Date.now() - 2 * 60_000).toISOString()).neq("status", "ok");
    return { monitor: m, falhas_agora: data ?? [] };
  },
  // 2. Logs recentes: erros capturados nas últimas 5 h
  async erros() {
    const g = await errorGroups(5 * 60);
    return { erros_5h: g.sort((a, b) => b.n - a.n).slice(0, 30).map((x) => ({ origem: x.source, vezes: x.n, mensagem: sanitize(x.message, 200) })) };
  },
  // 3. Funcionamento atual x esperado: volumes das últimas 5 h contra a média de 5 h dos últimos 7 dias
  async comparacao() {
    const now = Date.now(), w = 5 * 3600_000, base0 = now - 7 * 864e5;
    const metrics: [string, string, string, [string, string]?][] = [
      ["mensagens_recebidas", "messages", "sent_at", ["direction", "in"]],
      ["mensagens_enviadas", "messages", "sent_at", ["direction", "out"]],
      ["leads_novos", "leads", "created_at"],
      ["automacoes_executadas", "automation_runs", "created_at"],
      ["respostas_ia", "ai_runs", "created_at"],
    ];
    const out: Report[] = [];
    for (const [name, table, col, f] of metrics) {
      const cur = await since(table, col, now - w, now, f);
      const base = (await since(table, col, base0, now - w, f)) / ((7 * 864e5 - w) / w);
      const drop = base >= 5 && cur < base * 0.3;
      const spike = base >= 5 && cur > base * 4;
      out.push({ metrica: name, ultimas_5h: cur, media_5h: Math.round(base * 10) / 10, alerta: drop ? "queda forte" : spike ? "pico anormal" : null });
    }
    return { comparacao: out };
  },
  // 4. Falhas recorrentes (7 dias)
  async recorrentes() {
    const { data } = await supabaseAdmin().from("ops_incidents").select("fingerprint, title, component").gte("first_seen", new Date(Date.now() - 7 * 864e5).toISOString());
    const c = new Map<string, { title: string; component: string; vezes: number }>();
    for (const i of data ?? []) { const x = c.get(i.fingerprint); if (x) x.vezes++; else c.set(i.fingerprint, { title: i.title, component: i.component, vezes: 1 }); }
    return { recorrentes: [...c.values()].filter((x) => x.vezes >= 2).sort((a, b) => b.vezes - a.vezes).slice(0, 15) };
  },
  // 5. Memória técnica: o que já tem solução conhecida
  async memoria() {
    const db = supabaseAdmin();
    const { data: open } = await db.from("ops_incidents").select("id, fingerprint, title, severity, level, status, synthetic, check_key").in("status", ["aberto", "investigando", "aguardando_aprovacao"]);
    const fps = (open ?? []).map((i) => i.fingerprint);
    const { data: sols } = fps.length ? await db.from("ops_solutions").select("fingerprint, status").in("fingerprint", fps).in("status", ["validada", "em_producao"]) : { data: [] };
    const known = new Set((sols ?? []).map((s) => s.fingerprint));
    return { abertos: (open ?? []).map((i) => ({ ...i, solucao_conhecida: known.has(i.fingerprint) })) };
  },
  // 6. Classifica e aciona o investigador (com limite diário e sem repetir o mesmo incidente em 24 h)
  async investigacoes(r) {
    const db = supabaseAdmin();
    const settings = await opsSettings();
    // Teste e ensaio só são investigados quando o dono pede
    const open = ((r.abertos ?? []) as { id: string; severity: string; status: string; title: string; synthetic: boolean; check_key: string | null }[])
      .filter((i) => i.status === "aberto" && i.severity !== "baixa" && !i.synthetic && !i.check_key?.startsWith("ensaio."));
    if (!githubConfigured()) return { investigacoes: [], investigacao_motivo: "OPS_GITHUB_TOKEN não configurado: investigação automática desligada" };
    const sevOrder: Record<string, number> = { critica: 0, alta: 1, media: 2 };
    open.sort((a, b) => sevOrder[a.severity]! - sevOrder[b.severity]!);
    const started: Report[] = [];
    for (const i of open) {
      const { count } = await db.from("ops_investigations").select("id", { count: "exact", head: true }).eq("incident_id", i.id).gte("created_at", new Date(Date.now() - 864e5).toISOString());
      if (count) continue;
      try {
        const s = await startInvestigation(i.id, { reason: "varredura de 5 horas" });
        started.push({ incidente: i.title, modo: s.mode });
      } catch (e) {
        started.push({ incidente: i.title, erro: sanitize((e as Error).message, 200) });
        if (/Limite/.test((e as Error).message)) break;
      }
      if (started.length >= settings.max_investigations_per_day) break;
    }
    return { investigacoes: started };
  },
  // 7. Relatório e limpeza do histórico
  async relatorio(r) {
    const db = supabaseAdmin();
    await db.from("ops_checks").delete().lt("ran_at", new Date(Date.now() - 3 * 864e5).toISOString());
    await db.from("ops_errors").delete().lt("at", new Date(Date.now() - 14 * 864e5).toISOString());
    const falhas = (r.falhas_agora as unknown[] | undefined)?.length ?? 0;
    const anomalias = ((r.comparacao as { alerta: string | null }[] | undefined) ?? []).filter((x) => x.alerta);
    const abertos = ((r.abertos as { severity: string }[] | undefined) ?? []);
    const graves = abertos.filter((i) => i.severity === "alta" || i.severity === "critica").length;
    const status = graves ? "atenção" : falhas || anomalias.length ? "observação" : "saudável";
    if (graves || anomalias.length) {
      await sendAlert([
        `📋 *Nexo CRM — varredura de 5 h: ${status}*`,
        `Problemas abertos: ${abertos.length} (${graves} graves)`,
        anomalias.length ? `Fora do normal: ${anomalias.map((a) => `${(a as unknown as { metrica: string }).metrica} (${a.alerta})`).join(", ")}` : "",
        ((r.investigacoes as unknown[]) ?? []).length ? `Investigações abertas agora: ${((r.investigacoes as unknown[]) ?? []).length}` : "",
        "Detalhes na Central de Autonomia.",
      ].filter(Boolean).join("\n"));
    }
    return { status_geral: status };
  },
};

/** Executa (ou retoma) a varredura. Retorna null se já há outra rodando normalmente. */
export async function runAudit(opts: { resumeOnly?: boolean } = {}) {
  const db = supabaseAdmin();
  const { data: running } = await db.from("ops_audits").select("*").eq("status", "rodando").maybeSingle();
  let audit = running;
  if (audit) {
    if (Date.now() - new Date(audit.heartbeat_at).getTime() < STALE_MS) return null; // outra execução está trabalhando
    await db.from("ops_actions").insert({ action: "varredura_retomada", details: { audit_id: audit.id, etapa: STEPS[audit.step] } });
  } else {
    if (opts.resumeOnly) return null;
    const { data, error } = await db.from("ops_audits").insert({}).select("*").single();
    if (error) return null; // corrida: outra acabou de começar
    audit = data;
  }
  let report = (audit.report ?? {}) as Report;
  for (let step = audit.step as number; step < STEPS.length; step++) {
    await db.from("ops_audits").update({ step, heartbeat_at: new Date().toISOString() }).eq("id", audit.id);
    try {
      report = { ...report, ...(await STEP_FN[STEPS[step]!](report)) };
    } catch (e) {
      logError("ops varredura", e, { etapa: STEPS[step]! });
      report = { ...report, [`erro_${STEPS[step]}`]: sanitize((e as Error).message, 300) };
    }
    await db.from("ops_audits").update({ step: step + 1, report, heartbeat_at: new Date().toISOString() }).eq("id", audit.id);
  }
  await db.from("ops_audits").update({ status: "concluida", finished_at: new Date().toISOString() }).eq("id", audit.id);
  return { id: audit.id as string, report };
}
