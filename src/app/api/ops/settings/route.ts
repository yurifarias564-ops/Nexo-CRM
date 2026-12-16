import { z } from "zod";
import { fail, HttpError, ok, readJson } from "@/lib/http";
import { audit as platformAudit, requireHouse } from "@/lib/platform/partners";
import { supabaseAdmin } from "@/lib/supabase/admin";
import { opsSettings } from "@/lib/ops/alerts";

export const runtime = "nodejs";

const Body = z.object({
  enabled: z.boolean(),
  alert_phone: z.string().regex(/^\d{10,15}$/).nullable(),
  alert_channel_id: z.string().uuid().nullable(),
  auto_publish_level1: z.boolean(),
  max_investigations_per_day: z.number().int().min(0).max(20),
});

export async function PUT(req: Request) {
  try {
    const ctx = await requireHouse();
    const b = Body.parse(await readJson(req, 5000));
    const cur = await opsSettings();
    if (b.auto_publish_level1 && !cur.auto_publish_level1 && new Date(cur.auto_publish_after).getTime() > Date.now())
      throw new HttpError(409, `A publicação automática só pode ser ligada a partir de ${new Date(cur.auto_publish_after).toLocaleDateString("pt-BR")} (30 dias de observação).`);
    const db = supabaseAdmin();
    if (b.alert_channel_id) {
      const { data } = await db.from("whatsapp_channels").select("id").eq("id", b.alert_channel_id).maybeSingle();
      if (!data) throw new HttpError(422, "Canal inválido");
    }
    await db.from("ops_settings").update({ ...b, updated_by: ctx.userId, updated_at: new Date().toISOString() }).eq("id", true);
    await db.from("ops_actions").insert({ action: "configuracao_alterada", actor_id: ctx.userId, details: b });
    await platformAudit(ctx.userId, null, "autonomia.configuracao", b);
    return ok({ settings: await opsSettings() });
  } catch (e) {
    return fail(e);
  }
}
