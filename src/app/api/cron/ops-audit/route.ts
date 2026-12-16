import { isCronRequest } from "@/lib/cron";
import { logError } from "@/lib/ops/errors";
import { runAudit } from "@/lib/ops/audit";
import { opsSettings, reportConfigFailure } from "@/lib/ops/alerts";

export const runtime = "nodejs";
export const maxDuration = 300;
export const dynamic = "force-dynamic";

/** Varredura profunda: a cada 5 horas (pg_cron). Retomável e sem execução duplicada. */
async function handle(req: Request) {
  if (!isCronRequest(req)) return new Response("unauthorized", { status: 401 });
  try {
    let enabled: boolean;
    try { enabled = (await opsSettings()).enabled; } catch (e) {
      await reportConfigFailure(e);
      return new Response("configuração da Central ilegível", { status: 500 });
    }
    if (!enabled) return Response.json({ skipped: "desligado" });
    const r = await runAudit();
    return Response.json(r ? { id: r.id, status: r.report.status_geral } : { skipped: "já existe varredura rodando" });
  } catch (e) {
    logError("cron ops-audit", e);
    return new Response("error", { status: 500 });
  }
}

export const GET = handle;
export const POST = handle;
