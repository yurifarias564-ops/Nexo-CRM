import "server-only";
import { supabaseAdmin } from "@/lib/supabase/admin";
import { errorGroups, runChecks, type CheckOut } from "./checks";
import { incidentAlert, opsSettings, reportConfigFailure, sendAlert, type OpsSettings } from "./alerts";
import { SEVERITY_LEVEL, type Severity } from "./shared";

const SEV_RANK: Record<Severity, number> = { baixa: 0, media: 1, alta: 2, critica: 3 };
const ALERT_EVERY_MS = 6 * 3600_000;
const OPEN = ["aberto", "investigando", "aguardando_aprovacao", "corrigido"];

interface Finding { fingerprint: string; component: string; check_key: string | null; title: string; message: string; severity: Severity; synthetic: boolean }

function errSeverity(source: string, n: number): Severity {
  if (/asaas|pix|pagamento|webhook/i.test(source)) return n >= 3 ? "alta" : "media";
  return n >= 20 ? "alta" : n >= 3 ? "media" : "baixa";
}

export interface MonitorResult { checks: number; problems: number; opened: number; resolved: number; alerts: number; skipped?: string; configOk?: boolean }

/** Monitor de 5 em 5 minutos: checagens → incidentes (abre, atualiza, resolve) → alertas. */
export async function runMonitor(opts: { alert?: boolean } = {}): Promise<MonitorResult> {
  const db = supabaseAdmin();
  // Configuração ilegível não vira padrão: ocorrência crítica + rota de emergência, e o monitor
  // continua checando (só os alertas normais ficam parados, porque não se sabe para onde mandar).
  let settings: OpsSettings | null = null;
  try { settings = await opsSettings(); } catch (e) { await reportConfigFailure(e); }
  if (settings && !settings.enabled) return { checks: 0, problems: 0, opened: 0, resolved: 0, alerts: 0, skipped: "desligado" };
  const alertOn = opts.alert !== false && Boolean(settings);
  const checks = await runChecks();
  const errors = await errorGroups(15).catch(() => []);

  await db.from("ops_checks").insert(checks.map((c) => ({ check_key: c.key, component: c.component, status: c.status, value: c.value ?? null, detail: c.detail.slice(0, 1000), ms: c.ms ?? null })));

  const findings: Finding[] = [
    ...checks.filter((c) => c.status !== "ok").map((c: CheckOut) => ({ fingerprint: `check:${c.key}`, component: c.component, check_key: c.key, title: c.title, message: c.detail, severity: c.severity, synthetic: false })),
    ...errors.map((g) => ({ fingerprint: `erro:${g.fingerprint}`, component: g.source, check_key: null, title: `Erro em ${g.source}`, message: `${g.n}× em 15 min: ${g.message}`.slice(0, 2000), severity: errSeverity(g.source, g.n), synthetic: g.synthetic })),
  ];
  const okKeys = new Set(checks.filter((c) => c.status === "ok").map((c) => `check:${c.key}`));
  if (settings) okKeys.add("check:config.ops"); // configuração voltou a carregar: a ocorrência pode ser resolvida

  const { data: open } = await db.from("ops_incidents").select("id, fingerprint, severity, status, occurrences, ok_streak, last_alert_at, title, component, message, synthetic").in("status", OPEN);
  const byFp = new Map((open ?? []).map((i) => [i.fingerprint as string, i]));
  let opened = 0, resolved = 0, alerts = 0;
  const now = new Date().toISOString();

  for (const f of findings) {
    const cur = byFp.get(f.fingerprint);
    if (cur) {
      const worse = SEV_RANK[f.severity] > SEV_RANK[cur.severity as Severity];
      const sev = worse ? f.severity : (cur.severity as Severity);
      // Voltou depois de "corrigido": a correção não resolveu
      const status = cur.status === "corrigido" ? "aberto" : cur.status;
      await db.from("ops_incidents").update({ last_seen: now, occurrences: cur.occurrences + 1, ok_streak: 0, severity: sev, level: SEVERITY_LEVEL[sev], message: f.message, status }).eq("id", cur.id);
      const late = !cur.last_alert_at || Date.now() - new Date(cur.last_alert_at).getTime() > ALERT_EVERY_MS;
      if (alertOn && SEV_RANK[sev] >= 1 && (worse || (late && SEV_RANK[sev] >= 2) || cur.status === "corrigido")) {
        const extra = cur.status === "corrigido" ? ["*Atenção:* voltou a acontecer depois da correção."] : worse ? ["*Piorou* desde o último aviso."] : ["Continua acontecendo."];
        if (await sendAlert(incidentAlert({ ...f, severity: sev }, extra))) { alerts++; await db.from("ops_incidents").update({ last_alert_at: now }).eq("id", cur.id); }
      }
      continue;
    }
    const { count: reopened } = await db.from("ops_incidents").select("id", { count: "exact", head: true }).eq("fingerprint", f.fingerprint).gte("first_seen", new Date(Date.now() - 7 * 864e5).toISOString());
    const { data: ins, error } = await db.from("ops_incidents").insert({
      fingerprint: f.fingerprint, component: f.component, check_key: f.check_key, title: f.title, message: f.message,
      severity: f.severity, level: SEVERITY_LEVEL[f.severity], synthetic: f.synthetic, reopened: reopened ?? 0,
    }).select("id").single();
    if (error || !ins) continue; // outra execução abriu ao mesmo tempo (índice único)
    opened++;
    await db.from("ops_actions").insert({ action: "incidente_aberto", incident_id: ins.id, details: { fingerprint: f.fingerprint, severity: f.severity } });
    if (alertOn && SEV_RANK[f.severity] >= 1) {
      const extra = [(reopened ?? 0) > 0 ? `*Reincidência:* ${reopened}ª vez em 7 dias.` : "", "*Correção:* ainda não feita — a Central vai investigar na próxima varredura."];
      if (await sendAlert(incidentAlert(f, extra))) { alerts++; await db.from("ops_incidents").update({ last_alert_at: now }).eq("id", ins.id); }
    }
  }

  // Resolve: checagem OK 2 vezes seguidas, ou erro de código sem repetir por 1 hora (12 rodadas)
  const seen = new Set(findings.map((f) => f.fingerprint));
  for (const i of open ?? []) {
    if (seen.has(i.fingerprint)) continue;
    const isCheck = i.fingerprint.startsWith("check:");
    if (isCheck && !okKeys.has(i.fingerprint)) continue; // checagem não rodou: não conclui nada
    const streak = (i.ok_streak as number) + 1;
    const needed = isCheck ? 2 : 12;
    if (streak < needed || i.status === "aguardando_aprovacao" || i.status === "investigando") {
      await db.from("ops_incidents").update({ ok_streak: streak }).eq("id", i.id);
      continue;
    }
    await db.from("ops_incidents").update({ ok_streak: streak, status: "resolvido", resolved_at: now }).eq("id", i.id);
    await db.from("ops_actions").insert({ action: "incidente_resolvido", incident_id: i.id, details: { estava: i.status } });
    if (i.status === "corrigido") await db.from("ops_solutions").update({ status: "em_producao" }).eq("id", (await db.from("ops_incidents").select("solution_id").eq("id", i.id).single()).data?.solution_id ?? "00000000-0000-0000-0000-000000000000");
    resolved++;
    if (alertOn && SEV_RANK[i.severity as Severity] >= 2 && i.last_alert_at) {
      if (await sendAlert(`✅ *Nexo CRM — ${i.synthetic ? "TESTE: " : ""}normalizado*\n*O quê:* ${i.title}\n*Onde:* ${i.component}\nAs checagens voltaram ao normal${i.status === "corrigido" ? " depois da correção publicada" : ""}.`)) alerts++;
    }
  }

  // Investigações esquecidas (o GitHub não respondeu em 3 h)
  const { data: expired } = await db.from("ops_investigations").update({ status: "expirada", finished_at: now }).in("status", ["na_fila", "rodando"]).lt("created_at", new Date(Date.now() - 3 * 3600_000).toISOString()).select("incident_id");
  if (expired?.length) await db.from("ops_incidents").update({ status: "aberto" }).in("id", expired.map((x) => x.incident_id)).eq("status", "investigando");

  return { checks: checks.length, problems: findings.length, opened, resolved, alerts, configOk: Boolean(settings) };
}
