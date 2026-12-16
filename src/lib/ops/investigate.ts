import "server-only";
import { z } from "zod";
import { supabaseAdmin } from "@/lib/supabase/admin";
import { envOptional } from "@/lib/env";
import { HttpError } from "@/lib/http";
import { autoPublishAllowed, opsSettings, sendAlert } from "./alerts";
import { closePr, dispatch, getPr, getPrFiles, githubConfigured, GithubError, mergePrAtSha } from "./github";
import { classifyFix, clip, maxLevel, sanitize, type Level } from "./shared";
import { decideApproval } from "./approval";

const appUrl = () => (envOptional("NEXT_PUBLIC_APP_URL") || "https://nexo-crm-jet.vercel.app").replace(/\/$/, "");

async function action(action: string, details: Record<string, unknown>, ids: { incident_id?: string | null; investigation_id?: string | null; actor_id?: string | null } = {}) {
  await supabaseAdmin().from("ops_actions").insert({ action, details, ...ids });
}

/** Ocorrência de ensaio: criada pela checagem "ensaio.*", só mexe em src/lib/ensaio e tests/unit.test.ts. */
export const isRehearsal = (i: { check_key?: string | null }) => Boolean(i.check_key?.startsWith("ensaio."));

/** Abre uma investigação no GitHub Actions. O payload não leva nenhum token. */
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
  const ensaio = isRehearsal(inc);

  const mode: "corrigir" | "diagnosticar" = !ensaio && (inc.level >= 3 || inc.severity === "critica") ? "diagnosticar" : "corrigir";
  const { data: inv, error } = await db.from("ops_investigations").insert({ incident_id: incidentId, mode, ensaio, used_solution_id: usedSolution?.id ?? null }).select("id").single();
  if (error || !inv) throw new Error(error?.message ?? "falha ao criar investigação");

  const task = {
    incident: { title: inc.title, component: inc.component, severity: inc.severity, check_key: inc.check_key, message: sanitize(inc.message ?? "", 1500), occurrences: inc.occurrences, reopened: inc.reopened, first_seen: inc.first_seen, last_seen: inc.last_seen, synthetic: inc.synthetic },
    errors: (errs ?? []).map((e) => ({ at: e.at, source: e.source, message: sanitize(e.message, 500), stack: clip((e.stack ?? "").split("\n"), 15, 200).join("\n"), context: e.context })),
    checks: (checks ?? []).map((c) => ({ at: c.ran_at, status: c.status, value: c.value, detail: sanitize(c.detail ?? "", 300) })),
    known_solutions: known.map((s) => ({ status: s.status, root_cause: sanitize(s.root_cause ?? "", 1500), fix_summary: sanitize(s.fix_summary ?? "", 1500), files: s.files, pr_url: s.pr_url, tests_ok: s.tests_ok })),
  };

  try {
    await dispatch("ops-investigate", { investigation_id: inv.id, mode, ensaio, callback_url: `${appUrl()}/api/ops/callback`, task });
  } catch (e) {
    await db.from("ops_investigations").update({ status: "falhou", finished_at: new Date().toISOString(), tests_output: sanitize((e as Error).message, 1000) }).eq("id", inv.id);
    throw e;
  }
  await db.from("ops_incidents").update({ status: "investigando" }).eq("id", incidentId);
  await action("investigacao_disparada", { mode, ensaio, reason: opts.reason, solucao_anterior: usedSolution?.id ?? null }, { incident_id: incidentId, investigation_id: inv.id, actor_id: opts.actorId ?? null });
  return { id: inv.id as string, mode, ensaio };
}

const FileSchema = z.object({ path: z.string().max(300), added: z.number().int().min(0), removed: z.number().int().min(0), patch: z.string().max(20_000).optional() });
const Sha = z.string().regex(/^[0-9a-f]{40}$/);
export const CallbackBody = z.object({
  investigation_id: z.string().uuid(),
  phase: z.enum(["started", "finished", "failed", "rolled_back", "rollback_failed"]),
  run_url: z.string().url().max(300).optional(),
  branch: z.string().max(200).optional(),
  pr_number: z.number().int().positive().optional(),
  pr_url: z.string().url().max(300).optional(),
  tested_sha: Sha.optional(),
  revert_sha: Sha.optional(),
  revert_pr_url: z.string().url().max(300).optional(),
  tests_ok: z.boolean().optional(),
  rejected: z.string().max(1000).optional(),
  tests_output: z.string().max(20_000).optional(),
  files: z.array(FileSchema).max(100).optional(),
  result: z.object({
    root_cause: z.string().max(6000).optional(), plan: z.string().max(6000).optional(), fix_summary: z.string().max(6000).optional(),
    recurrence_risk: z.string().max(2000).optional(), prevention: z.string().max(3000).optional(), monitor_rule: z.string().max(2000).optional(), tests_run: z.string().max(3000).optional(),
  }).partial().optional(),
  usage: z.object({ input_tokens: z.number().optional(), output_tokens: z.number().optional(), cost_usd: z.number().optional() }).partial().optional(),
  error: z.string().max(4000).optional(),
});
export type CallbackBodyT = z.infer<typeof CallbackBody>;

type Inc = { id: string; title: string; component: string; level: Level; fingerprint: string; message: string | null; synthetic: boolean; check_key: string | null };

/**
 * Retorno do GitHub Actions, já autenticado por OIDC (rota /api/ops/callback).
 * `runId` vem do token assinado: prende a investigação à primeira execução que respondeu.
 */
export async function handleCallback(b: CallbackBodyT, runId: string) {
  const db = supabaseAdmin();
  const { data: inv } = await db.from("ops_investigations").select("*, ops_incidents(*)").eq("id", b.investigation_id).maybeSingle();
  if (!inv) throw new HttpError(404, "não encontrado");
  if (inv.gh_run_id && String(inv.gh_run_id) !== runId && !b.phase.startsWith("roll")) throw new HttpError(409, "investigação ligada a outra execução");
  const inc = (Array.isArray(inv.ops_incidents) ? inv.ops_incidents[0] : inv.ops_incidents) as Inc;
  const now = new Date().toISOString();

  if (b.phase === "started") {
    if (inv.status !== "na_fila") throw new HttpError(409, "investigação já iniciada");
    await db.from("ops_investigations").update({ status: "rodando", run_url: b.run_url ?? null, gh_run_id: Number(runId) }).eq("id", inv.id);
    return { ok: true };
  }

  if (b.phase === "rolled_back" || b.phase === "rollback_failed") {
    if (inv.decision !== "aprovada") throw new HttpError(409, "não há rollback pendente");
    const ok = b.phase === "rolled_back";
    await db.from("ops_investigations").update({ decision: ok ? "revertida" : "aprovada", revert_sha: b.revert_sha ?? null, revert_pr_url: b.revert_pr_url ?? null }).eq("id", inv.id);
    if (ok && inv.solution_id) await db.from("ops_solutions").update({ status: "revertida" }).eq("id", inv.solution_id);
    if (ok) await db.from("ops_incidents").update({ status: "aberto", ok_streak: 0 }).eq("id", inc.id).neq("status", "ignorado");
    await action(ok ? "rollback_concluido" : "rollback_falhou", { revert_sha: b.revert_sha ?? null, pr: b.revert_pr_url ?? null, erro: b.error ? sanitize(b.error, 500) : null, run: b.run_url ?? null }, { incident_id: inc.id, investigation_id: inv.id });
    await sendAlert(ok
      ? `↩️ *Nexo CRM — ${isRehearsal(inc) ? "ENSAIO: " : ""}correção revertida*\n*O quê:* ${inc.title}\nA reversão passou pela CI e foi publicada por PR.`
      : `⚠️ *Nexo CRM — o rollback falhou*\n*O quê:* ${inc.title}\n${b.error ? sanitize(b.error, 300) : ""}\nNada foi publicado. Veja: ${b.run_url ?? ""}`);
    return { ok: true };
  }

  if (!["na_fila", "rodando"].includes(inv.status)) throw new HttpError(409, "investigação já encerrada");

  if (b.phase === "failed") {
    await db.from("ops_investigations").update({ status: "falhou", finished_at: now, run_url: b.run_url ?? inv.run_url, gh_run_id: Number(runId), tests_output: sanitize(b.error ?? "falhou", 8000) }).eq("id", inv.id);
    await db.from("ops_incidents").update({ status: "aberto" }).eq("id", inc.id).eq("status", "investigando");
    await action("investigacao_falhou", { erro: sanitize(b.error ?? "", 500) }, { incident_id: inc.id, investigation_id: inv.id });
    return { ok: true };
  }

  // finished — tudo que decide (arquivos, testes, SHA, PR) vem do job "publicar", que não roda código da IA
  const files = b.files ?? [];
  const hasFix = inv.mode === "corrigir" && files.length > 0 && Boolean(b.pr_number) && Boolean(b.tested_sha) && b.tests_ok === true;
  const fixClass = files.length ? classifyFix(files) : { level: 3 as Level, reason: b.rejected ? `patch recusado: ${b.rejected}` : inv.mode === "diagnosticar" ? "problema crítico: só diagnóstico, sem alterar código" : "a IA não produziu alteração" };
  const level = maxLevel(inc.level, fixClass.level);
  const testsOk = files.length ? b.tests_ok === true : null;
  const r = b.result ?? {};

  const { data: sol } = await db.from("ops_solutions").insert({
    fingerprint: inc.fingerprint, component: inc.component, error_message: sanitize(inc.message ?? "", 1000),
    root_cause: r.root_cause ? sanitize(r.root_cause, 4000) : null, files: files.map((f) => f.path).slice(0, 50),
    fix_summary: r.fix_summary ? sanitize(r.fix_summary, 4000) : null, code_version: b.tested_sha ?? null,
    tests_run: "typecheck, lint, test:unit e test:db no job validar (sem credenciais)" + (r.tests_run ? ` — IA: ${sanitize(r.tests_run, 1500)}` : ""),
    tests_ok: testsOk, status: hasFix ? "validada" : "nao_validada", validated_at: hasFix ? now : null,
    recurrence_risk: r.recurrence_risk ? sanitize(r.recurrence_risk, 1000) : null, prevention: r.prevention ? sanitize(r.prevention, 2000) : null,
    monitor_rule: r.monitor_rule ? sanitize(r.monitor_rule, 1000) : null, pr_url: b.pr_url ?? null,
  }).select("id").single();

  await db.from("ops_investigations").update({
    status: "concluida", finished_at: now, gh_run_id: Number(runId), root_cause: r.root_cause ? sanitize(r.root_cause, 4000) : null, plan: r.plan ? sanitize(r.plan, 4000) : null,
    files: files.map((f) => f.path).slice(0, 100), level, level_reason: fixClass.reason, branch: b.branch ?? null, pr_number: b.pr_number ?? null, pr_url: b.pr_url ?? null,
    tested_sha: b.tested_sha ?? null, commit_sha: b.tested_sha ?? null, tests_ok: testsOk, rejected: b.rejected ? sanitize(b.rejected, 500) : null,
    tests_output: b.tests_output ? sanitize(b.tests_output, 8000) : null, run_url: b.run_url ?? inv.run_url,
    tokens_in: b.usage?.input_tokens ?? null, tokens_out: b.usage?.output_tokens ?? null, cost_usd: b.usage?.cost_usd ?? null, solution_id: sol?.id ?? null,
  }).eq("id", inv.id);

  await db.from("ops_incidents").update({ status: hasFix ? "aguardando_aprovacao" : "aberto", solution_id: sol?.id ?? null }).eq("id", inc.id);
  await action("investigacao_concluida", { level, motivo_nivel: fixClass.reason, testes_ok: testsOk, sha_testado: b.tested_sha ?? null, pr: b.pr_url ?? null }, { incident_id: inc.id, investigation_id: inv.id });

  const settings = await opsSettings();
  const lines = [
    `🧪 *Nexo CRM — ${isRehearsal(inc) ? "ENSAIO: " : inc.synthetic ? "TESTE: " : ""}investigação concluída*`,
    `*O quê:* ${inc.title}`,
    r.root_cause ? `*Causa provável (texto da IA):* ${sanitize(r.root_cause, 400)}` : "",
    b.rejected ? `*Patch recusado pela validação:* ${sanitize(b.rejected, 200)}` : "",
    hasFix ? `*Correção:* PR com ${files.length} arquivo(s) — nível ${level}: ${fixClass.reason}` : `*Correção:* não preparada (${fixClass.reason})`,
    files.length ? `*Testes (GitHub, sem credenciais):* ${testsOk ? "passaram ✅" : "falharam ❌ — não pode ser publicada"}` : "",
  ];
  if (hasFix && level === 1 && autoPublishAllowed(settings) && !inc.synthetic && !isRehearsal(inc)) {
    try {
      await approve(inv.id, null);
      lines.push("*Publicação:* automática (nível 1). Rollback disponível na Central.");
    } catch (e) {
      lines.push(`*Publicação automática não feita:* ${sanitize((e as Error).message, 200)}`);
    }
  } else if (hasFix) {
    lines.push("*Sua aprovação:* necessária — abra a Central de Autonomia.");
  }
  await sendAlert(lines.filter(Boolean).join("\n"));
  return { ok: true };
}

async function loadDecidable(invId: string) {
  const { data: inv } = await supabaseAdmin().from("ops_investigations").select("*, ops_incidents(id, title, synthetic, check_key)").eq("id", invId).maybeSingle();
  if (!inv) throw new HttpError(404, "Investigação não encontrada");
  return inv as typeof inv & { ops_incidents: { id: string; title: string; synthetic: boolean; check_key: string | null } };
}

/** Invalida a aprovação: o PR mudou depois dos testes. Exige nova execução e nova aprovação. */
async function invalidate(inv: Awaited<ReturnType<typeof loadDecidable>>, reason: string, actorId: string | null) {
  const db = supabaseAdmin();
  await db.from("ops_investigations").update({ status: "invalidada", invalid_reason: reason.slice(0, 500) }).eq("id", inv.id);
  if (inv.solution_id) await db.from("ops_solutions").update({ status: "nao_validada", validated_at: null }).eq("id", inv.solution_id);
  await db.from("ops_incidents").update({ status: "aberto" }).eq("id", inv.ops_incidents.id).eq("status", "aguardando_aprovacao");
  if (inv.pr_number) await closePr(inv.pr_number, `Aprovação invalidada pela Central de Autonomia: ${reason}. É preciso investigar e testar de novo.`).catch(() => {});
  await action("aprovacao_invalidada", { motivo: reason, sha_testado: inv.tested_sha }, { incident_id: inv.ops_incidents.id, investigation_id: inv.id, actor_id: actorId });
  await sendAlert(`⚠️ *Nexo CRM — aprovação invalidada*\n*O quê:* ${inv.ops_incidents.title}\n*Motivo:* ${reason}\nNada foi publicado. Rode a investigação de novo.`);
}

/**
 * Publicar: só o commit exato que passou nos testes. Confere o head e os arquivos do PR;
 * se mudou qualquer coisa, invalida. O merge vai com `sha` = SHA testado (o GitHub recusa se o head mudar
 * no meio do caminho) e a proteção da main ainda exige a CI "testes" verde neste commit.
 */
export async function approve(invId: string, actorId: string | null) {
  const db = supabaseAdmin();
  const inv = await loadDecidable(invId);
  if (inv.status !== "concluida" || !inv.pr_number || !inv.tested_sha) throw new HttpError(409, "Não há correção testada para publicar");
  if (inv.tests_ok !== true) throw new HttpError(409, "Os testes não passaram: esta correção não pode ser publicada");
  if (inv.decision) throw new HttpError(409, "Esta correção já foi decidida");

  const [pr, prFiles] = await Promise.all([getPr(inv.pr_number), getPrFiles(inv.pr_number)]);
  const verdict = decideApproval({ testedSha: inv.tested_sha, testedFiles: inv.files ?? [], pr, prFiles });
  if (!verdict.ok) {
    if (verdict.invalidate) await invalidate(inv, verdict.reason, actorId);
    throw new HttpError(409, verdict.invalidate ? `Aprovação invalidada: ${verdict.reason}. Rode a investigação de novo.` : verdict.reason);
  }

  let sha: string;
  try {
    sha = await mergePrAtSha(inv.pr_number, inv.tested_sha, `Autonomia: ${inv.ops_incidents.title}`);
  } catch (e) {
    if (e instanceof GithubError && e.status === 409) {
      await invalidate(inv, "o PR mudou durante o merge (head diferente do SHA testado)", actorId);
      throw new HttpError(409, "Aprovação invalidada: o PR mudou durante o merge.");
    }
    if (e instanceof GithubError && e.status === 405) throw new HttpError(409, `O GitHub não permitiu o merge: ${e.message}. Normalmente é a CI "testes" ainda rodando ou reprovada, ou a main andou (atualize e teste de novo).`);
    throw e;
  }
  const now = new Date().toISOString();
  await db.from("ops_investigations").update({ decision: "aprovada", decided_by: actorId, decided_at: now, merged_sha: sha }).eq("id", invId);
  await db.from("ops_incidents").update({ status: "corrigido", ok_streak: 0 }).eq("id", inv.ops_incidents.id);
  await action("correcao_publicada", { pr: inv.pr_url, sha_testado: inv.tested_sha, merged_sha: sha, automatico: actorId === null }, { incident_id: inv.ops_incidents.id, investigation_id: invId, actor_id: actorId });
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

/** Rollback: o workflow reverte numa branch, abre PR, espera a CI e faz o merge preso ao SHA. */
export async function rollback(invId: string, actorId: string) {
  const inv = await loadDecidable(invId);
  if (inv.decision !== "aprovada" || !inv.merged_sha) throw new HttpError(409, "Só dá para reverter uma correção publicada");
  await dispatch("ops-rollback", { investigation_id: invId, sha: inv.merged_sha, callback_url: `${appUrl()}/api/ops/callback` });
  await action("rollback_solicitado", { merged_sha: inv.merged_sha }, { incident_id: inv.ops_incidents.id, investigation_id: invId, actor_id: actorId });
}
