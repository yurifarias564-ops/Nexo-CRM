import { z } from "zod";
import { requireApiContext } from "@/lib/auth";
import { fail, HttpError, ok, readJson } from "@/lib/http";
import { supabaseServer } from "@/lib/supabase/server";
import { readLead } from "@/lib/ai/reader";
import { rateLimit } from "@/lib/rate-limit";

export const runtime = "nodejs";
export const maxDuration = 90;

const Body = z.object({ leadId: z.string().uuid() });

/** "Ler agora": a IA lê todas as conversas do lead e aplica tag/etapa na hora. */
export async function POST(req: Request) {
  try {
    const ctx = await requireApiContext();
    const { leadId } = Body.parse(await readJson(req, 1000));
    // O usuário precisa enxergar o lead (vendedor só os dele)
    const sb = await supabaseServer();
    const { data: lead } = await sb.from("leads").select("id").eq("id", leadId).eq("organization_id", ctx.org.id).maybeSingle();
    if (!lead) throw new HttpError(404, "Lead não encontrado");
    await rateLimit(`ai-reader:${ctx.org.id}`, 30, 60);
    const out = await readLead(ctx.org.id, leadId, "full");
    if (out.skipped) throw new HttpError(409, out.skipped);
    return ok(out);
  } catch (e) {
    return fail(e);
  }
}
