import { z } from "zod";
import { fail, HttpError, ok, readJson } from "@/lib/http";
import { requireHouse } from "@/lib/platform/partners";
import { supabaseAdmin } from "@/lib/supabase/admin";
import { startInvestigation } from "@/lib/ops/investigate";

export const runtime = "nodejs";

/** Detalhe de um incidente: o que aconteceu, investigações, solução, checagens e trilha. */
export async function GET(_req: Request, { params }: { params: Promise<{ id: string }> }) {
  try {
    await requireHouse();
    const { id } = await params;
    const db = supabaseAdmin();
    const { data: inc } = await db.from("ops_incidents").select("*").eq("id", id).maybeSingle();
    if (!inc) throw new HttpError(404, "Incidente não encontrado");
    const [inv, sols, checks, errs, acts] = await Promise.all([
      db.from("ops_investigations").select("id, mode, status, created_at, finished_at, root_cause, plan, files, level, level_reason, branch, pr_url, pr_number, tested_sha, merged_sha, tests_ok, tests_output, run_url, tokens_in, tokens_out, cost_usd, decision, decided_at, used_solution_id, solution_id, invalid_reason, rejected, ensaio, revert_pr_url, revert_sha").eq("incident_id", id).order("created_at", { ascending: false }),
      db.from("ops_solutions").select("*").eq("fingerprint", inc.fingerprint).order("created_at", { ascending: false }).limit(10),
      inc.check_key ? db.from("ops_checks").select("ran_at, status, value, detail").eq("check_key", inc.check_key).order("ran_at", { ascending: false }).limit(24) : Promise.resolve({ data: [] }),
      inc.fingerprint.startsWith("erro:") ? db.from("ops_errors").select("at, source, message, context").eq("fingerprint", inc.fingerprint.slice(5)).order("at", { ascending: false }).limit(20) : Promise.resolve({ data: [] }),
      db.from("ops_actions").select("at, action, actor_id, details").eq("incident_id", id).order("at", { ascending: false }).limit(50),
    ]);
    return ok({ incident: inc, investigations: inv.data ?? [], solutions: sols.data ?? [], checks: checks.data ?? [], errors: errs.data ?? [], actions: acts.data ?? [] });
  } catch (e) {
    return fail(e);
  }
}

const Body = z.object({ action: z.enum(["investigar", "ignorar", "reabrir"]) });

export async function POST(req: Request, { params }: { params: Promise<{ id: string }> }) {
  try {
    const ctx = await requireHouse();
    const { id } = await params;
    const { action } = Body.parse(await readJson(req, 500));
    const db = supabaseAdmin();
    if (action === "investigar") return ok(await startInvestigation(id, { actorId: ctx.userId, reason: "pedido manual na Central" }));
    const status = action === "ignorar" ? "ignorado" : "aberto";
    const { error } = await db.from("ops_incidents").update({ status, ...(action === "ignorar" ? { resolved_at: new Date().toISOString() } : { resolved_at: null, ok_streak: 0 }) }).eq("id", id);
    if (error) throw new HttpError(409, action === "reabrir" ? "Já existe um incidente aberto igual a este" : error.message);
    await db.from("ops_actions").insert({ action: `incidente_${action === "ignorar" ? "ignorado" : "reaberto"}`, incident_id: id, actor_id: ctx.userId, details: {} });
    return ok({ status });
  } catch (e) {
    return fail(e);
  }
}
