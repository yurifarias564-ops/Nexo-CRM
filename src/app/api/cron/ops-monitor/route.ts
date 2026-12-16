import { isCronRequest } from "@/lib/cron";
import { logError } from "@/lib/ops/errors";
import { runMonitor } from "@/lib/ops/monitor";
import { runAudit } from "@/lib/ops/audit";
import { opsSettings } from "@/lib/ops/alerts";

export const runtime = "nodejs";
export const maxDuration = 120;
export const dynamic = "force-dynamic";

/** Monitor da Central de Autonomia: a cada 5 min (pg_cron). Sem IA. Também retoma varredura interrompida. */
async function handle(req: Request) {
  if (!isCronRequest(req)) return new Response("unauthorized", { status: 401 });
  try {
    if (!(await opsSettings()).enabled) return Response.json({ skipped: "desligado" });
    const monitor = await runMonitor();
    const audit = await runAudit({ resumeOnly: true }).catch((e) => { logError("ops varredura", e); return null; });
    return Response.json({ monitor, auditResumed: Boolean(audit) });
  } catch (e) {
    logError("cron ops-monitor", e);
    return new Response("error", { status: 500 });
  }
}

export const GET = handle;
export const POST = handle;
