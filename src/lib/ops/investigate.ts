import "server-only";
import { createHash, randomBytes, timingSafeEqual } from "node:crypto";
import { z } from "zod";
import { supabaseAdmin } from "@/lib/supabase/admin";
import { envOptional } from "@/lib/env";
import { HttpError } from "@/lib/http";
import { autoPublishAllowed, opsSettings, sendAlert } from "./alerts";
import { closePr, dispatch, githubConfigured, mergePr } from "./github";
import { classifyFix, clip, maxLevel, sanitize, type Level } from "./shared";

const hash = (t: string) => createHash("sha256").update(t).digest("hex");
const appUrl = () => (envOptional("NEXT_PUBLIC_APP_URL") || "https://nexo-crm-jet.vercel.app").replace(/\/$/, "");

async function action(action: string, details: Record<string, unknown>, ids: { incident_id?: string | null; investigation_id?: string | null; actor_id?: string | null } = {}) {
  await supabaseAdmin().from("ops_actions").insert({ action, details, ...ids });
}

/** Abre uma investigação no GitHub Actions (Claude Code em branch isolada). */
export async function startInvestigation(incidentId: string, opts: { actorId?: string | null; reason: string }) {
  const db = supabaseAdmin();
  if (!githubConfigured()) throw new HttpError(409, "Falta configurar OPS_GITHUB_TOKEN na Vercel para o agente rodar no GitHub.");
  const settings = await opsSettings();
  const { data: inc } = await db.from("ops_incidents").select("*").eq("id", incidentId).maybeSingle();
  if (!inc) throw new HttpError(404, "Incidente não encontrado");
  if (["resolvido", "ignorado"].includes(inc.status)) throw new HttpError(409, "Incidente já encerrado");

  const { count: active } = await db.from("ops_investigations").select("id", { count: "exact", head: true }).eq("incident_id", incidentId).in("status", ["na_fila", "rodando"]);
  if (active) throw new HttpError(409, "Já existe uma investigação em andamento para este incidente");
  const { count: today } = await db.from("ops_investigations").select("id", { count: "exact", head: true }).gte("created_at", new Date(Date.now() - 864e5).toISOString());
  if ((today ?? 0) >= settings.max_investigations_per_day) throw new HttpError(429, `Limite de ${settings.max_investigations_per_day} investigações por dia atingido`);

  // Contexto mínimo e limpo: sem conversas nem dados de cliente
  const [{ data: errs }, { data: checks }, { data: sols }] = await Promise.all([
    inc.fingerprint.startsWith("erro:")
      ? db.from("ops_errors").select("at, source, message, stack, context").eq("fingerprint", inc.fingerprint.slice(5)).order("at", { ascending: false }).limit(5)
      : Promise.resolve({ data: [] as { at: string; source: string; message: string; stack: string | null; context: unknown }[] }),
    inc.check_key ? db.from("ops_checks").select("ran_at, status, value, detail").eq("check_key", inc.check_key).order("ran_at", { ascending: false }).limit(8) : Promise.resolve({ data: [] as { ran_at: string; status: string; value: number | null; detail: string | null }[] }),
    db.from("ops_solutions").select("id, status, root_cause, fix_summary, files, pr_url, tests_ok, created_at").eq("fingerprint", inc.fingerprint).in("status", ["validada", "em_producao", "revertida", "rejeitada"]).order("created_at", { ascending: false }).limit(3),
  ]);
  const known = sols ?? [];
  const usedSolution = known.find((s) => s.status === "validada" || s.status === "em_producao") ?? null;

  const mode: "corrigir" | "diagnosticar" = inc.level >= 3 || inc.severity === "critica" ? "diagnosticar" : "corrigir";
  const token = randomBytes(32).toString("hex");
  const { data: inv, error } = await db.from("ops_investigations").insert({
    incident_id: incidentId, mode, callback_hash: hash(token), callback_expires_at: new Date(Date.now() + 3 * 3600_000).toISOString(), used_solution_id: usedSolution?.id ?? null,
  }).select("id").single();
  if (error || !inv) throw new Error(error?.message ?? "falha ao criar investigação");

  const task = {
    incident: { title: inc.title, component: inc.component, severity: inc.severity, check_key: inc.check_key, message: sanitize(inc.message ?? "", 1500), occurrences: inc.occurrences, reopened: inc.reopened, first_seen: inc.first_seen, last_seen: inc.last_seen, synthetic: inc.synthetic },
    errors: (errs ?? []).map((e) => ({ at: e.at, source: e.source, message: sanitize(e.message, 500), stack: clip((e.stack ?? "").split("\n"), 15, 200).join("\n"), context: e.context })),
    checks: (checks ?? []).map((c) => ({ at: c.ran_at, status: c.status, value: c.value, detail: sanitize(c.detail ?? "", 300) })),
    known_solutions: known.map((s) => ({ status: s.status, root_cause: sanitize(s.root_cause ?? "", 1500), fix_summary: sanitize(s.fix_summary ?? "", 1500), files: s.files, pr_url: s.pr_url, tests_ok: s.tests_ok })),
  };

  try {
    await dispatch("ops-investigate", { investigation_id: inv.id, mode, callback_url: `${appUrl()}/api/ops/callback`, callback_token: token, task });
  } catch (e) {
    await db.from("ops_investigations").update({ status: "falhou", finished_at: new Date().toISOString(), tests_output: sanitize((e as Error).message, 1000) }).eq("id", inv.id);
    throw e;
  }
  await db.from("ops_incidents").update({ status: "investigando" }).eq("id", incidentId);
  await action("investigacao_disparada", { mode, reason: opts.reason, solucao_anterior: usedSolution?.id ?? null }, { incident_id: incidentId, investigation_id: inv.id, actor_id: opts.actorId ?? null });
  return { id: inv.id as string, mode };
}

const FileSchema = z.object({ path: z.string().max(300), added: z.number().int().min(0), removed: z.number().int().min(0), patch: z.string().max(20_000).optional() });
export const CallbackBody = z.object({
  investigation_id: z.string().uuid(),
  token: z.string().min(32).max(128),
  phase: z.enum(["started", "finished", "failed", "rolled_back", "rollback_failed"]),
  run_url: z.string().url().max(300).optional(),
  branch: z.string().max(200).optional(),
  pr_number: z.number().int().positive().optional(),
  pr_url: z.string().url().max(300).optional(),
  commit_sha: z.string().max(64).optional(),
  revert_sha: z.string().max(64).optional(),
  tests_ok: z.boolean().optional(),
  tests_output: z.string().max(20_000).optional(),
  files: z.array(FileSchema).max(100).optional(),
  result: z.object({
    root_cause: z.string().max(6000).optional(), plan: z.string().max(6000).optional(), fix_summary: z.string().max(6000).optional(),
    recurrence_risk: z.string().max(2000).optional(), prevention: z.string().max(3000).optional(), monitor_rule: z.string().max(2000).optional(), tests_run: z.string().max(3000).optional(),
  }).partial().optional(),
  usage: z.object({ input_tokens: z.number().optional(), output_tokens: z.number().optional(), cost_usd: z.number().optional() }).partial().optional(),
  error: z.string().max(4000).optional(),
});

/** Retorno do GitHub Actions. O nível e o "testes passaram" vêm do workflow, nunca da palavra da IA. */
export async function handleCallback(b: z.infer<typeof CallbackBody>) {
  const db = supabaseAdmin();
  const { data: inv } = await db.from("ops_investigations").select("*, ops_incidents(*)").eq("id", b.investigation_id).maybeSingle();
  if (!inv) throw new HttpError(404, "não encontrado");
  const want = Buffer.from(inv.callback_hash, "hex"), got = Buffer.from(hash(b.token), "hex");
  if (want.length !== got.length || !timingSafeEqual(want, got) || new Date(inv.callback_expires_at).getTime() < Date.now()) throw new HttpError(401, "token inválido");
  const inc = (Array.isArray(inv.ops_incidents) ? inv.ops_incidents[0] : inv.ops_incidents) as Record<string, unknown> & { id: string; title: string; component: string; level: Level; fingerprint: string; message: string | null; synthetic: boolean };
  const now = new Date().toISOString();

  if (b.phase === "started") {
    await db.from("ops_investigations").update({ status: "rodando", run_url: b.run_url ?? null }).eq("id", inv.id);
    return { ok: true };
  }

  if (b.phase === "rolled_back" || b.phase === "rollback_failed") {
    const ok = b.phase === "rolled_back";
    await db.from("ops_investigations").update({ decision: ok ? "revertida" : inv.decision, callback_expires_at: now }).eq("id", inv.id);
    if (ok && inv.solution_id) await db.from("ops_solutions").update({ status: "revertida" }).eq("id", inv.solution_id);
    if (ok) await db.from("ops_incidents").update({ status: "aberto", ok_streak: 0 }).eq("id", inc.id);
    await action(ok ? "rollback_concluido" : "rollback_falhou", { revert_sha: b.revert_sha ?? null, tests_ok: b.tests_ok ?? null, erro: b.error ? sanitize(b.error, 500) : null }, { incident_id: inc.id, investigation_id: inv.id });
    await sendAlert(ok ? `↩️ *Nexo CRM — correção revertida*\n*O quê:* ${inc.title}\nA versão anterior voltou para produção.` : `⚠️ *Nexo CRM — o rollback falhou*\n*O quê:* ${inc.title}\nVeja o GitHub Actions: ${b.run_url ?? ""}`);
    return { ok: true };
  }

  if (b.phase === "failed") {
    await db.from("ops_investigations").update({ status: "falhou", finished_at: now, run_url: b.run_url ?? inv.run_url, tests_output: sanitize(b.error ?? "falhou", 8000), callback_expires_at: now }).eq("id", inv.id);
    await db.from("ops_incidents").update({ status: "aberto" }).eq("id", inc.id).eq("status", "investigando");
    await action("investigacao_falhou", { erro: sanitize(b.error ?? "", 500) }, { incident_id: inc.id, investigation_id: inv.id });
    return { ok: true };
  }

  // finished
  const files = b.files ?? [];
  const hasFix = inv.mode === "corrigir" && files.length > 0 && Boolean(b.pr_number);
  const fixClass = hasFix ? classifyFix(files) : { level: 3 as Level, reason: inv.mode === "diagnosticar" ? "problema crítico: só diagnóstico, sem alterar código" : "a IA não produziu alteração" };
  const level = maxLevel(inc.level, fixClass.level);
  const testsOk = hasFix ? b.tests_ok === true : null;
  const r = b.result ?? {};

  const { data: sol } = await db.from("ops_solutions").insert({
    fingerprint: inc.fingerprint, component: inc.component, error_message: sanitize(inc.message ?? "", 1000),
    root_cause: r.root_cause ? sanitize(r.root_cause, 4000) : null, files: files.map((f) => f.path).slice(0, 50),
    fix_summary: r.fix_summary ? sanitize(r.fix_summary, 4000) : null, code_version: b.commit_sha ?? null,
    tests_run: r.tests_run ? sanitize(r.tests_run, 2000) : "npm run typecheck, lint, test:unit, test:db (rodados pelo workflow)",
    tests_ok: testsOk, status: hasFix && testsOk ? "validada" : "nao_validada", validated_at: hasFix && testsOk ? now : null,
    recurrence_risk: r.recurrence_risk ? sanitize(r.recurrence_risk, 1000) : null, prevention: r.prevention ? sanitize(r.prevention, 2000) : null,
    monitor_rule: r.monitor_rule ? sanitize(r.monitor_rule, 1000) : null, pr_url: b.pr_url ?? null,
  }).select("id").single();

  await db.from("ops_investigations").update({
    status: "concluida", finished_at: now, callback_expires_at: now, root_cause: r.root_cause ? sanitize(r.root_cause, 4000) : null, plan: r.plan ? sanitize(r.plan, 4000) : null,
    files: files.map((f) => f.path).slice(0, 100), level, level_reason: fixClass.reason, branch: b.branch ?? null, pr_number: b.pr_number ?? null, pr_url: b.pr_url ?? null,
    commit_sha: b.commit_sha ?? null, tests_ok: testsOk, tests_output: b.tests_output ? sanitize(b.tests_output, 8000) : null, run_url: b.run_url ?? inv.run_url,
    tokens_in: b.usage?.input_tokens ?? null, tokens_out: b.usage?.output_tokens ?? null, cost_usd: b.usage?.cost_usd ?? null, solution_id: sol?.id ?? null,
  }).eq("id", inv.id);

  const awaiting = hasFix && testsOk;
  await db.from("ops_incidents").update({ status: awaiting ? "aguardando_aprovacao" : "aberto", solution_id: sol?.id ?? null }).eq("id", inc.id);
  await action("investigacao_concluida", { level, motivo_nivel: fixClass.reason, testes_ok: testsOk, pr: b.pr_url ?? null }, { incident_id: inc.id, investigation_id: inv.id });

  const settings = await opsSettings();
  const lines = [
    `🧪 *Nexo CRM — ${inc.synthetic ? "TESTE: " : ""}investigação concluída*`,
    `*O quê:* ${inc.title}`,
    r.root_cause ? `*Causa provável:* ${sanitize(r.root_cause, 400)}` : "",
    hasFix ? `*Correção:* preparada (${files.length} arquivo(s)) — nível ${level}: ${fixClass.reason}` : `*Correção:* não aplicada (${fixClass.reason})`,
    hasFix ? `*Testes:* ${testsOk ? "passaram ✅" : "falharam ❌ — a correção não pode ser publicada"}` : "",
  ];
  if (awaiting && level === 1 && autoPublishAllowed(settings) && !inc.synthetic) {
    try {
      await approve(inv.id, null);
      lines.push("*Publicação:* automática (nível 1, testes aprovados). Rollback disponível na Central.");
    } catch (e) {
      lines.push(`*Publicação automática falhou:* ${sanitize((e as Error).message, 200)} — aprove na Central.`);
    }
  } else if (awaiting) {
    lines.push("*Sua aprovação:* necessária — abra a Central de Autonomia para aprovar ou rejeitar.");
  }
  await sendAlert(lines.filter(Boolean).join("\n"));
  return { ok: true };
}

async function loadDecidable(invId: string) {
  const { data: inv } = await supabaseAdmin().from("ops_investigations").select("*, ops_incidents(id, title, synthetic)").eq("id", invId).maybeSingle();
  if (!inv) throw new HttpError(404, "Investigação não encontrada");
  return inv as typeof inv & { ops_incidents: { id: string; title: string; synthetic: boolean } };
}

/** Publicar: merge do PR (a Vercel publica a main). Só com testes aprovados pelo workflow. */
export async function approve(invId: string, actorId: string | null) {
  const db = supabaseAdmin();
  const inv = await loadDecidable(invId);
  if (inv.status !== "concluida" || !inv.pr_number) throw new HttpError(409, "Não há correção pronta para publicar");
  if (inv.tests_ok !== true) throw new HttpError(409, "Os testes não passaram: esta correção não pode ser publicada");
  if (inv.decision) throw new HttpError(409, "Esta correção já foi decidida");
  const sha = await mergePr(inv.pr_number, `Autonomia: ${inv.ops_incidents.title}`);
  const now = new Date().toISOString();
  await db.from("ops_investigations").update({ decision: "aprovada", decided_by: actorId, decided_at: now, merged_sha: sha }).eq("id", invId);
  await db.from("ops_incidents").update({ status: "corrigido", ok_streak: 0 }).eq("id", inv.ops_incidents.id);
  await action("correcao_publicada", { pr: inv.pr_url, merged_sha: sha, automatico: actorId === null }, { incident_id: inv.ops_incidents.id, investigation_id: invId, actor_id: actorId });
  return { merged_sha: sha };
}

export async function reject(invId: string, actorId: string) {
  const db = supabaseAdmin();
  const inv = await loadDecidable(invId);
  if (inv.decision) throw new HttpError(409, "Esta correção já foi decidida");
  if (inv.pr_number) await closePr(inv.pr_number, "Rejeitada na Central de Autonomia.");
  await db.from("ops_investigations").update({ decision: "rejeitada", decided_by: actorId, decided_at: new Date().toISOString() }).eq("id", invId);
  if (inv.solution_id) await db.from("ops_solutions").update({ status: "rejeitada" }).eq("id", inv.solution_id);
  await db.from("ops_incidents").update({ status: "aberto" }).eq("id", inv.ops_incidents.id).eq("status", "aguardando_aprovacao");
  await action("correcao_rejeitada", { pr: inv.pr_url }, { incident_id: inv.ops_incidents.id, investigation_id: invId, actor_id: actorId });
}

/** Rollback: o workflow reverte o commit publicado, roda os testes e publica a reversão. */
export async function rollback(invId: string, actorId: string) {
  const db = supabaseAdmin();
  const inv = await loadDecidable(invId);
  if (inv.decision !== "aprovada" || !inv.merged_sha) throw new HttpError(409, "Só dá para reverter uma correção publicada");
  const token = randomBytes(32).toString("hex");
  await db.from("ops_investigations").update({ callback_hash: hash(token), callback_expires_at: new Date(Date.now() + 2 * 3600_000).toISOString() }).eq("id", invId);
  await dispatch("ops-rollback", { investigation_id: invId, sha: inv.merged_sha, callback_url: `${appUrl()}/api/ops/callback`, callback_token: token });
  await action("rollback_solicitado", { merged_sha: inv.merged_sha }, { incident_id: inv.ops_incidents.id, investigation_id: invId, actor_id: actorId });
}
