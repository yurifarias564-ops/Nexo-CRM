import { PUBLISH_WINDOW_MS } from "@/lib/ops/state";
import { fail, ok } from "@/lib/http";
import { requireHouse } from "@/lib/platform/partners";
import { supabaseAdmin } from "@/lib/supabase/admin";
import { opsSettings } from "@/lib/ops/alerts";
import { githubConfigured, githubRepo } from "@/lib/ops/github";

export const runtime = "nodejs";

const nextAudit = () => {
  // pg_cron '17 */5 * * *' em UTC: horas 0, 5, 10, 15, 20 aos 17 min
  const d = new Date();
  for (let i = 0; i < 48; i++) {
    const c = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate(), d.getUTCHours() + i, 17));
    if (c.getUTCHours() % 5 === 0 && c.getTime() > d.getTime()) return c.toISOString();
  }
  return null;
};

/** Central de Autonomia: tudo que a tela precisa numa chamada. Só o dono da plataforma. */
export async function GET() {
  try {
    await requireHouse();
    const db = supabaseAdmin();
    const since30 = new Date(Date.now() - 30 * 864e5).toISOString();
    const [settings, incidents, investigations, audits, solutions, actions, lastCheck, checksNow, channels] = await Promise.all([
      opsSettings().then((v) => ({ v, erro: null as string | null }), (e: Error) => ({ v: null, erro: e.message })),
      db.from("ops_incidents").select("*").order("last_seen", { ascending: false }).limit(200),
      db.from("ops_investigations").select("*").order("created_at", { ascending: false }).limit(100),
      db.from("ops_audits").select("id, started_at, finished_at, status, step, report").order("started_at", { ascending: false }).limit(20),
      db.from("ops_solutions").select("*").order("created_at", { ascending: false }).limit(100),
      db.from("ops_actions").select("id, at, actor_id, action, incident_id, investigation_id, details").order("at", { ascending: false }).limit(100),
      db.from("ops_checks").select("ran_at").order("ran_at", { ascending: false }).limit(1).maybeSingle(),
      db.from("ops_checks").select("check_key, component, status, detail, ran_at").gte("ran_at", new Date(Date.now() - 6 * 60_000).toISOString()).order("ran_at", { ascending: false }),
      db.from("whatsapp_channels").select("id, name, provider, status"),
    ]);
    // Sem a tarefa enviada à IA nem campos internos (select * mantém compatibilidade antes/depois da migração)
    const inv = (investigations.data ?? []).map(({ task: _t, callback_hash: _h, ...r }) => ({ ...r, publish_stale: r.publish_status === "pendente" && Date.now() - new Date(r.publish_requested_at ?? 0).getTime() > PUBLISH_WINDOW_MS }));
    const recent = inv.filter((i) => i.created_at >= since30);
    const cost = {
      investigacoes_30d: recent.length,
      tokens_in_30d: recent.reduce((n, i) => n + (i.tokens_in ?? 0), 0),
      tokens_out_30d: recent.reduce((n, i) => n + (i.tokens_out ?? 0), 0),
      custo_usd_30d: Math.round(recent.reduce((n, i) => n + Number(i.cost_usd ?? 0), 0) * 100) / 100,
    };
    // Última rodada de cada checagem
    const latest = new Map<string, { check_key: string; component: string; status: string; detail: string | null; ran_at: string }>();
    for (const c of checksNow.data ?? []) if (!latest.has(c.check_key)) latest.set(c.check_key, c);
    return ok({
      settings: settings.v, configError: settings.erro, github: { configured: githubConfigured(), repo: githubRepo() },
      channels: channels.data ?? [],
      lastCheckAt: lastCheck.data?.ran_at ?? null, nextAuditAt: nextAudit(),
      checks: [...latest.values()].sort((a, b) => (a.status === b.status ? a.check_key.localeCompare(b.check_key) : a.status === "fail" ? -1 : b.status === "fail" ? 1 : a.status === "warn" ? -1 : 1)),
      incidents: incidents.data ?? [], investigations: inv, audits: audits.data ?? [], solutions: solutions.data ?? [], actions: actions.data ?? [], cost,
    });
  } catch (e) {
    return fail(e);
  }
}
