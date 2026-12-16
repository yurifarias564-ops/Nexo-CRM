import { logError } from "@/lib/ops/errors";
import { isCronRequest } from "@/lib/cron";
import { processReaderDue } from "@/lib/ai/reader";

export const runtime = "nodejs";
export const maxDuration = 60;
export const dynamic = "force-dynamic";

/** Leitura automática: chamado a cada minuto pelo pg_cron (só quando há conversa vencida). */
async function handle(req: Request) {
  if (!isCronRequest(req)) return new Response("unauthorized", { status: 401 });
  try {
    return Response.json(await processReaderDue(50_000));
  } catch (e) {
    logError("cron ai-reader", e);
    return new Response("error", { status: 500 });
  }
}

export const GET = handle;
export const POST = handle;
