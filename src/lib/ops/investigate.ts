import "server-only";
import { z } from "zod";
import { supabaseAdmin } from "@/lib/supabase/admin";
import { HttpError } from "@/lib/http";
import { autoPublishAllowed, opsSettings, sendAlert } from "./alerts";
import { dispatchWorkflow, githubConfigured, OPS_WORKFLOWS } from "./github";
import { classifyFix, clip, maxLevel, sanitize, type Level } from "./shared";
import {
  canConfirmRollback, canRequestPublish, canRequestRollback, gateClose, gateInvestigate, gatePublish, gateRollback, type InvState,
} from "./state";

// Fluxo: a Central REGISTRA o pedido e DISPARA um workflow na main (token só com "Actions").
// O workflow pergunta à Central pelo portão (gate, autenticado por OIDC) o que fazer, age pelo
// próprio token do GitHub (sujeito à proteção da main) e devolve o resultado pelo callback (OIDC).

const MAX_TASK_CHARS = 50_000;

async function action(action: string, details: Record<string, unknown>, ids: { incident_id?: string | null; investigation_id?: string | null; actor_id?: string | null } = {}) {
  await supabaseAdmin().from("ops_actions").insert({ action, details, ...ids });
}

/** Ocorrência de ensaio: criada pela checagem "ensaio.*", só mexe em src/lib/ensaio e tests/unit.test.ts. */
export const isRehearsal = (i: { check_key?: string | null }) => Boolean(i.check_key?.startsWith("ensaio."));

type Inc = { id: string; title: string; component: string; level: Level; fingerprint: string; message: string | null; synthetic: boolean; check_key: string | null };
type Inv = InvState & { id: string; incident_id: string; mode: string; ensaio: boolean; files: string[]; solution_id: string | null; pr_url: string | null; run_url: string | null; task: unknown; rollback_run_id: number | null; publish_run_id: number | null; ops_incidents: Inc };

async function loadInv(invId: string): Promise<Inv> {
  const { data } = await supabaseAdmin().from("ops_investigations").select("*, ops_incidents(*)").eq("id", invId).maybeSingle();
  if (!data) throw new HttpError(404, "Investigação não encontrada");
  const inc = Array.isArray(data.ops_incidents) ? data.ops_incidents[0] : data.ops_incidents;
  return { ...(data as unknown as Inv), ops_incidents: inc as Inc };
}

/** Abre uma investigação: guarda a tarefa na Central e dispara o workflow só com o ID. */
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

  const task = {
    incident: { title: inc.title, component: inc.component, severity: inc.severity, check_key: inc.check_key, message: sanitize(inc.message ?? "", 1500), occurrences: inc.occurrences, reopened: inc.reopened, first_seen: inc.first_seen, last_seen: inc.last_seen, synthetic: inc.synthetic },
    errors: (errs ?? []).map((e) => ({ at: e.at, source: e.source, message: sanitize(e.message, 500), stack: clip((e.stack ?? "").split("\n"), 15, 200).join("\n"), context: e.context })),
    checks: (checks ?? []).map((c) => ({ at: c.ran_at, status: c.status, value: c.value, detail: sanitize(c.detail ?? "", 300) })),
    known_solutions: known.map((s) => ({ status: s.status, root_cause: sanitize(s.root_cause ?? "", 1500), fix_summary: sanitize(s.fix_summary ?? "", 1500), files: s.files, pr_url: s.pr_url, tests_ok: s.tests_ok })),
  };
  while (JSON.stringify(task).length > MAX_TASK_CHARS && (task.errors.length || task.known_solutions.length)) {
    if (task.errors.length) task.errors.pop(); else task.known_solutions.pop();
  }

  const { data: inv, error } = await db.from("ops_investigations").insert({ incident_id: incidentId, mode, ensaio, task, used_solution_id: usedSolution?.id ?? null }).select("id").single();
  if (error || !inv) throw new Error(error?.message ?? "falha ao criar investigação");
  try {
    await dispatchWorkflow(OPS_WORKFLOWS.investigar, { investigation_id: inv.id });
  } catch (e) {
    await db.from("ops_investigations").update({ status: "falhou", finished_at: new Date().toISOString(), tests_output: sanitize((e as Error).message, 1000) }).eq("id", inv.id);
    throw e;
  }
  await db.from("ops_incidents").update({ status: "investigando" }).eq("id", incidentId);
  await action("investigacao_disparada", { mode, ensaio, reason: opts.reason, solucao_anterior: usedSolution?.id ?? null }, { incident_id: incidentId, investigation_id: inv.id, actor_id: opts.actorId ?? null });
  return { id: inv.id as string, mode, ensaio };
}

// ---------------------------------------------------------------------------------------------
// Portão: o workflow (OIDC) pergunta o que fazer. Cada liberação é única (troca de estado atômica).
// ---------------------------------------------------------------------------------------------

export const GateBody = z.object({ investigation_id: z.string().uuid(), kind: z.enum(["investigar", "publicar", "fechar", "reverter"]) });
export const GATE_WORKFLOW: Record<z.infer<typeof GateBody>["kind"], string> = {
  investigar: OPS_WORKFLOWS.investigar, publicar: OPS_WORKFLOWS.publicar, fechar: OPS_WORKFLOWS.publicar, reverter: OPS_WORKFLOWS.reverter,
};

export async function gate(b: z.infer<typeof GateBody>, runId: string) {
  const db = supabaseAdmin();
  const inv = await loadInv(b.investigation_id);
  const now = Date.now();
  const deny = async (reason: string) => {
    await action("portao_recusado", { tipo: b.kind, motivo: reason, run_id: runId }, { incident_id: inv.incident_id, investigation_id: inv.id });
    throw new HttpError(409, reason);
  };
  // Troca de estado condicionada ao estado lido: se outra execução chegou antes, ninguém é liberado duas vezes
  const claim = async (from: Record<string, string>, to: Record<string, unknown>) => {
    let q = db.from("ops_investigations").update(to).eq("id", inv.id);
    for (const [k, v] of Object.entries(from)) q = q.eq(k, v);
    const { data } = await q.select("id");
    if (!data?.length) await deny("pedido já consumido por outra execução");
  };

  if (b.kind === "investigar") {
    const v = gateInvestigate(inv, now);
    if (!v.ok) return deny(v.reason);
    await claim({ status: "na_fila" }, { status: "rodando", gh_run_id: Number(runId) });
    return { mode: inv.mode, ensaio: inv.ensaio, task: inv.task };
  }
  if (b.kind === "publicar") {
    const v = gatePublish(inv, now);
    if (!v.ok) return deny(v.reason);
    await claim({ publish_status: "pendente" }, { publish_status: "em_andamento", publish_run_id: Number(runId) });
    return { pr_number: inv.pr_number, tested_sha: inv.tested_sha, files: inv.files ?? [], title: `Autonomia: ${inv.ops_incidents.title}`.slice(0, 200) };
  }
  if (b.kind === "fechar") {
    const v = gateClose(inv);
    if (!v.ok) return deny(v.reason);
    await claim({ publish_status: "fechar" }, { publish_status: "fechando", publish_run_id: Number(runId) });
    return { pr_number: inv.pr_number, motivo: "Rejeitada na Central de Autonomia." };
  }
  const v = gateRollback(inv, now);
  if (!v.ok) return deny(v.reason);
  await claim({ rollback_status: "confirmado" }, { rollback_status: "em_andamento", rollback_run_id: Number(runId) });
  return { merged_sha: inv.merged_sha };
}

// ---------------------------------------------------------------------------------------------
// Callback (OIDC) — fases por workflow
// ---------------------------------------------------------------------------------------------

const FileSchema = z.object({
  path: z.string().max(300), added: z.number().int().min(0), removed: z.number().int().min(0), patch: z.string().max(20_000).optional(),
  // Classificação do validador confiável (versão da main). Ausente → nível 3 (proteção por padrão).
  novo: z.boolean().optional(), zona: z.string().max(60).optional(), nivel: z.number().int().min(1).max(3).optional(),
  motivos: z.array(z.string().max(300)).max(10).optional(),
});
const Sha = z.string().regex(/^[0-9a-f]{40}$/);
export const CallbackBody = z.object({
  investigation_id: z.string().uuid(),
  phase: z.enum(["finished", "failed", "published", "publish_failed", "invalidated", "closed", "rolled_back", "rollback_failed"]),
  run_url: z.string().url().max(300).optional(),
  branch: z.string().max(200).optional(),
  pr_number: z.number().int().positive().optional(),
  pr_url: z.string().url().max(300).optional(),
  tested_sha: Sha.optional(),
  merged_sha: Sha.optional(),
  revert_sha: Sha.optional(),
  revert_pr_url: z.string().url().max(300).optional(),
  tests_ok: z.boolean().optional(),
  rejected: z.string().max(1000).optional(),
  tests_output: z.string().max(20_000).optional(),
  files: z.array(FileSchema).max(100).optional(),
  politica_sha: z.string().regex(/^[0-9a-f]{64}$/).optional(),
  result: z.object({
    root_cause: z.string().max(6000).optional(), plan: z.string().max(6000).optional(), fix_summary: z.string().max(6000).optional(),
    recurrence_risk: z.string().max(2000).optional(), prevention: z.string().max(3000).optional(), monitor_rule: z.string().max(2000).optional(), tests_run: z.string().max(3000).optional(),
  }).partial().optional(),
  usage: z.object({ input_tokens: z.number().optional(), output_tokens: z.number().optional(), cost_usd: z.number().optional() }).partial().optional(),
  error: z.string().max(4000).optional(),
});
export type CallbackBodyT = z.infer<typeof CallbackBody>;

export const CALLBACK_WORKFLOW: Record<CallbackBodyT["phase"], string> = {
  finished: OPS_WORKFLOWS.investigar, failed: OPS_WORKFLOWS.investigar,
  published: OPS_WORKFLOWS.publicar, publish_failed: OPS_WORKFLOWS.publicar, invalidated: OPS_WORKFLOWS.publicar, closed: OPS_WORKFLOWS.publicar,
  rolled_back: OPS_WORKFLOWS.reverter, rollback_failed: OPS_WORKFLOWS.reverter,
};

export async function handleCallback(b: CallbackBodyT, runId: string) {
  const db = supabaseAdmin();
  const inv = await loadInv(b.investigation_id);
  const inc = inv.ops_incidents;
  const now = new Date().toISOString();
  const run = Number(runId);

  // Cada retorno só vale da MESMA execução que passou pelo portão
  if (["finished", "failed"].includes(b.phase) && Number(inv.gh_run_id) !== run) throw new HttpError(409, "execução diferente da liberada pelo portão");
  if (["published", "publish_failed", "invalidated", "closed"].includes(b.phase) && Number(inv.publish_run_id) !== run) throw new HttpError(409, "execução diferente da liberada pelo portão");
  if (["rolled_back", "rollback_failed"].includes(b.phase) && Number(inv.rollback_run_id) !== run) throw new HttpError(409, "execução diferente da liberada pelo portão");

  switch (b.phase) {
    case "published": {
      if (inv.publish_status !== "em_andamento" || !b.merged_sha) throw new HttpError(409, "publicação não estava em andamento");
      await db.from("ops_investigations").update({ publish_status: "publicada", decision: "aprovada", decided_at: now, merged_sha: b.merged_sha, publish_error: null }).eq("id", inv.id);
      await db.from("ops_incidents").update({ status: "corrigido", ok_streak: 0 }).eq("id", inc.id);
      await action("correcao_publicada", { pr: inv.pr_url, sha_testado: inv.tested_sha, merged_sha: b.merged_sha, run: b.run_url ?? null }, { incident_id: inc.id, investigation_id: inv.id });
      await sendAlert(`✅ *Nexo CRM — ${isRehearsal(inc) ? "ENSAIO: " : ""}correção publicada*\n*O quê:* ${inc.title}\nMerge do commit testado ${inv.tested_sha?.slice(0, 8)} pela proteção da main (PR + CI).`);
      return { ok: true };
    }
    case "publish_failed": {
      if (inv.publish_status !== "em_andamento") throw new HttpError(409, "publicação não estava em andamento");
      await db.from("ops_investigations").update({ publish_status: "falhou", publish_error: sanitize(b.error ?? "falhou", 500) }).eq("id", inv.id);
      await action("publicacao_falhou", { erro: sanitize(b.error ?? "", 500), run: b.run_url ?? null }, { incident_id: inc.id, investigation_id: inv.id });
      await sendAlert(`⚠️ *Nexo CRM — publicação não feita*\n*O quê:* ${inc.title}\n*Motivo:* ${sanitize(b.error ?? "", 300)}\nNada foi publicado. Dá para pedir de novo na Central quando a CI estiver verde.`);
      return { ok: true };
    }
    case "invalidated": {
      if (inv.publish_status !== "em_andamento") throw new HttpError(409, "publicação não estava em andamento");
      const reason = sanitize(b.error ?? "o PR mudou depois dos testes", 500);
      await db.from("ops_investigations").update({ status: "invalidada", publish_status: "fechada", invalid_reason: reason }).eq("id", inv.id);
      if (inv.solution_id) await db.from("ops_solutions").update({ status: "nao_validada", validated_at: null }).eq("id", inv.solution_id);
      await db.from("ops_incidents").update({ status: "aberto" }).eq("id", inc.id).eq("status", "aguardando_aprovacao");
      await action("aprovacao_invalidada", { motivo: reason, sha_testado: inv.tested_sha }, { incident_id: inc.id, investigation_id: inv.id });
      await sendAlert(`⚠️ *Nexo CRM — aprovação invalidada*\n*O quê:* ${inc.title}\n*Motivo:* ${reason}\nNada foi publicado e o PR foi fechado. Rode a investigação de novo.`);
      return { ok: true };
    }
    case "closed": {
      await db.from("ops_investigations").update({ publish_status: "fechada" }).eq("id", inv.id).eq("publish_status", "fechando");
      return { ok: true };
    }
    case "rolled_back":
    case "rollback_failed": {
      if (inv.rollback_status !== "em_andamento") throw new HttpError(409, "não há rollback em andamento");
      const ok = b.phase === "rolled_back";
      await db.from("ops_investigations").update({ rollback_status: ok ? "concluido" : "falhou", decision: ok ? "revertida" : inv.decision, revert_sha: b.revert_sha ?? null, revert_pr_url: b.revert_pr_url ?? null }).eq("id", inv.id);
      if (ok && inv.solution_id) await db.from("ops_solutions").update({ status: "revertida" }).eq("id", inv.solution_id);
      if (ok) await db.from("ops_incidents").update({ status: "aberto", ok_streak: 0 }).eq("id", inc.id).neq("status", "ignorado");
      await action(ok ? "rollback_concluido" : "rollback_falhou", { revert_sha: b.revert_sha ?? null, pr: b.revert_pr_url ?? null, erro: b.error ? sanitize(b.error, 500) : null, run: b.run_url ?? null }, { incident_id: inc.id, investigation_id: inv.id });
      await sendAlert(ok
        ? `↩️ *Nexo CRM — ${isRehearsal(inc) ? "ENSAIO: " : ""}correção revertida*\n*O quê:* ${inc.title}\nA reversão passou pela CI e foi publicada por PR.`
        : `⚠️ *Nexo CRM — o rollback falhou*\n*O quê:* ${inc.title}\n${b.error ? sanitize(b.error, 300) : ""}\nNada foi publicado. Veja: ${b.run_url ?? ""}`);
      return { ok: true };
    }
  }

  // finished / failed (ops-autofix) — investigação precisa estar rodando
  if (inv.status !== "rodando") throw new HttpError(409, "investigação não está rodando");
  if (b.phase === "failed") {
    await db.from("ops_investigations").update({ status: "falhou", finished_at: now, run_url: b.run_url ?? inv.run_url, tests_output: sanitize(b.error ?? "falhou", 8000) }).eq("id", inv.id);
    await db.from("ops_incidents").update({ status: "aberto" }).eq("id", inc.id).eq("status", "investigando");
    await action("investigacao_falhou", { erro: sanitize(b.error ?? "", 500) }, { incident_id: inc.id, investigation_id: inv.id });
    return { ok: true };
  }

  // Tudo que decide (arquivos, testes, SHA, PR) vem do job "publicar" do ops-autofix, que não roda código da IA
  const files = b.files ?? [];
  const hasFix = inv.mode === "corrigir" && files.length > 0 && Boolean(b.pr_number) && Boolean(b.tested_sha) && b.tests_ok === true;
  const fixClass = files.length ? classifyFix(files, { politicaSha: b.politica_sha ?? "" }) : { level: 3 as Level, reason: b.rejected ? `patch recusado: ${b.rejected}` : inv.mode === "diagnosticar" ? "problema crítico: só diagnóstico, sem alterar código" : "a IA não produziu alteração" };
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
    status: "concluida", finished_at: now, root_cause: r.root_cause ? sanitize(r.root_cause, 4000) : null, plan: r.plan ? sanitize(r.plan, 4000) : null,
    files: files.map((f) => f.path).slice(0, 100), level, level_reason: fixClass.reason, branch: b.branch ?? null, pr_number: b.pr_number ?? null, pr_url: b.pr_url ?? null,
    tested_sha: b.tested_sha ?? null, commit_sha: b.tested_sha ?? null, tests_ok: testsOk, rejected: b.rejected ? sanitize(b.rejected, 500) : null,
    tests_output: b.tests_output ? sanitize(b.tests_output, 8000) : null, run_url: b.run_url ?? inv.run_url,
    tokens_in: b.usage?.input_tokens ?? null, tokens_out: b.usage?.output_tokens ?? null, cost_usd: b.usage?.cost_usd ?? null, solution_id: sol?.id ?? null,
  }).eq("id", inv.id);

  await db.from("ops_incidents").update({ status: hasFix ? "aguardando_aprovacao" : "aberto", solution_id: sol?.id ?? null }).eq("id", inc.id);
  await action("investigacao_concluida", { level, motivo_nivel: fixClass.reason, testes_ok: testsOk, sha_testado: b.tested_sha ?? null, pr: b.pr_url ?? null }, { incident_id: inc.id, investigation_id: inv.id });

  const settings = await opsSettings().catch(() => null);
  const lines = [
    `🧪 *Nexo CRM — ${isRehearsal(inc) ? "ENSAIO: " : inc.synthetic ? "TESTE: " : ""}investigação concluída*`,
    `*O quê:* ${inc.title}`,
    r.root_cause ? `*Causa provável (texto da IA):* ${sanitize(r.root_cause, 400)}` : "",
    b.rejected ? `*Patch recusado pela validação:* ${sanitize(b.rejected, 200)}` : "",
    hasFix ? `*Correção:* PR com ${files.length} arquivo(s) — nível ${level}: ${fixClass.reason}` : `*Correção:* não preparada (${fixClass.reason})`,
    files.length ? `*Testes (GitHub, sem credenciais):* ${testsOk ? "passaram ✅" : "falharam ❌ — não pode ser publicada"}` : "",
  ];
  if (hasFix && level === 1 && settings && autoPublishAllowed(settings) && !inc.synthetic && !isRehearsal(inc)) {
    try {
      await approve(inv.id, null);
      lines.push("*Publicação:* pedida automaticamente (nível 1). O GitHub confere o commit e a CI antes do merge.");
    } catch (e) {
      lines.push(`*Publicação automática não feita:* ${sanitize((e as Error).message, 200)}`);
    }
  } else if (hasFix) {
    lines.push("*Sua aprovação:* necessária — abra a Central de Autonomia.");
  }
  await sendAlert(lines.filter(Boolean).join("\n"));
  return { ok: true };
}

// ---------------------------------------------------------------------------------------------
// Ações do dono (Central)
// ---------------------------------------------------------------------------------------------

/** Aprovar = registrar o pedido de publicação e disparar o ops-publicar (quem faz o merge é ele). */
export async function approve(invId: string, actorId: string | null) {
  const db = supabaseAdmin();
  const inv = await loadInv(invId);
  const v = canRequestPublish(inv);
  if (!v.ok) throw new HttpError(409, v.reason);
  // Condicionado ao estado lido: dois cliques ao mesmo tempo não geram dois pedidos
  let q = db.from("ops_investigations").update({ publish_status: "pendente", publish_requested_at: new Date().toISOString(), publish_error: null, decided_by: actorId })
    .eq("id", invId).is("decision", null);
  q = inv.publish_status ? q.eq("publish_status", inv.publish_status) : q.is("publish_status", null);
  if (inv.publish_requested_at) q = q.eq("publish_requested_at", inv.publish_requested_at);
  const { data } = await q.select("id");
  if (!data?.length) throw new HttpError(409, "Esta correção já foi decidida ou o pedido já foi feito");
  try {
    await dispatchWorkflow(OPS_WORKFLOWS.publicar, { investigation_id: invId, acao: "publicar" });
  } catch (e) {
    await db.from("ops_investigations").update({ publish_status: "falhou", publish_error: sanitize((e as Error).message, 500) }).eq("id", invId);
    throw e;
  }
  await action("publicacao_pedida", { sha_testado: inv.tested_sha, pr: inv.pr_url, automatico: actorId === null }, { incident_id: inv.incident_id, investigation_id: invId, actor_id: actorId });
  return { requested: true };
}

export async function reject(invId: string, actorId: string) {
  const db = supabaseAdmin();
  const inv = await loadInv(invId);
  if (inv.decision) throw new HttpError(409, "Esta correção já foi decidida");
  if (inv.publish_status === "pendente" || inv.publish_status === "em_andamento") throw new HttpError(409, "A publicação já foi pedida");
  await db.from("ops_investigations").update({ decision: "rejeitada", decided_by: actorId, decided_at: new Date().toISOString(), publish_status: inv.pr_number ? "fechar" : null }).eq("id", invId);
  if (inv.solution_id) await db.from("ops_solutions").update({ status: "rejeitada" }).eq("id", inv.solution_id);
  await db.from("ops_incidents").update({ status: "aberto" }).eq("id", inv.incident_id).eq("status", "aguardando_aprovacao");
  if (inv.pr_number) await dispatchWorkflow(OPS_WORKFLOWS.publicar, { investigation_id: invId, acao: "fechar" }).catch(() => {});
  await action("correcao_rejeitada", { pr: inv.pr_url }, { incident_id: inv.incident_id, investigation_id: invId, actor_id: actorId });
}

/** Rollback, 1º clique: só registra e devolve o que será revertido. Nada é disparado. */
export async function requestRollback(invId: string, actorId: string) {
  const db = supabaseAdmin();
  const inv = await loadInv(invId);
  const v = canRequestRollback(inv);
  if (!v.ok) throw new HttpError(409, v.reason);
  const at = new Date().toISOString();
  await db.from("ops_investigations").update({ rollback_status: "aguardando_confirmacao", rollback_requested_at: at, rollback_requested_by: actorId, rollback_confirmed_at: null, rollback_confirmed_by: null }).eq("id", invId);
  await action("rollback_solicitado", { merged_sha: inv.merged_sha }, { incident_id: inv.incident_id, investigation_id: invId, actor_id: actorId });
  return {
    rollback: {
      merged_sha: inv.merged_sha, tested_sha: inv.tested_sha, pr_url: inv.pr_url, files: inv.files ?? [], title: inv.ops_incidents.title,
      requested_at: at, confirm_until: new Date(Date.now() + 15 * 60_000).toISOString(),
    },
  };
}

/** Rollback, 2º clique: "Confirmar publicação da reversão". Só aqui o workflow é disparado. */
export async function confirmRollback(invId: string, actorId: string) {
  const db = supabaseAdmin();
  const inv = await loadInv(invId);
  const v = canConfirmRollback(inv, Date.now());
  if (!v.ok) throw new HttpError(409, v.reason);
  const { data } = await db.from("ops_investigations").update({ rollback_status: "confirmado", rollback_confirmed_at: new Date().toISOString(), rollback_confirmed_by: actorId })
    .eq("id", invId).eq("rollback_status", "aguardando_confirmacao").select("id");
  if (!data?.length) throw new HttpError(409, "A reversão já foi confirmada ou cancelada");
  try {
    await dispatchWorkflow(OPS_WORKFLOWS.reverter, { investigation_id: invId });
  } catch (e) {
    await db.from("ops_investigations").update({ rollback_status: "falhou" }).eq("id", invId);
    throw e;
  }
  await action("rollback_confirmado", { merged_sha: inv.merged_sha }, { incident_id: inv.incident_id, investigation_id: invId, actor_id: actorId });
}

export async function cancelRollback(invId: string, actorId: string) {
  const { data } = await supabaseAdmin().from("ops_investigations").update({ rollback_status: "cancelado" }).eq("id", invId).eq("rollback_status", "aguardando_confirmacao").select("incident_id");
  if (!data?.length) throw new HttpError(409, "Não há reversão aguardando confirmação");
  await action("rollback_cancelado", {}, { incident_id: data[0]!.incident_id, investigation_id: invId, actor_id: actorId });
}
