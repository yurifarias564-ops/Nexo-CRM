import { z } from "zod";
import { requireApiContext } from "@/lib/auth";
import { fail, HttpError, ok, readJson } from "@/lib/http";
import { supabaseAdmin } from "@/lib/supabase/admin";

export const runtime = "nodejs";
export const maxDuration = 60;

/**
 * Relatório diário no WhatsApp: ponte com a Central de Relatórios (Apps Script).
 * A Central guarda horário, grupo e envio; aqui o gestor só vê e ajusta, pelo
 * Painel do gestor. A linha da empresa na Central é a que tem o link do checklist.
 */
const CENTRAL_URL = process.env.CENTRAL_REPORTS_URL
  || "https://script.google.com/macros/s/AKfycbzoXz7NXEcZSo1QS8CVvmHsxQj4awt6l-W7UMSAlr4vofj_9oZ8qmlGZwJeDSouadHXkg/exec";

async function central(orgId: string, action: string, hora?: string | boolean) {
  const key = process.env.CENTRAL_REPORTS_KEY;
  if (!key) throw new HttpError(503, "Falta a chave da Central de Relatórios no servidor (variável CENTRAL_REPORTS_KEY no Vercel).");
  const { data: link } = await supabaseAdmin().from("team_share_links").select("token").eq("organization_id", orgId).maybeSingle();
  if (!link?.token) throw new HttpError(404, "Esta empresa ainda não tem link do checklist. Crie em Configurar.");
  const r = await fetch(CENTRAL_URL, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ key, sheet: `nexo:${link.token}`, action, hora }),
    redirect: "follow",
    cache: "no-store",
  });
  const j = (await r.json().catch(() => null)) as { ok?: boolean; result?: unknown; error?: string } | null;
  if (!j) throw new HttpError(502, "A Central de Relatórios não respondeu. Tente de novo.");
  if (!j.ok) throw new HttpError(422, j.error || "A Central recusou o pedido.");
  return j.result;
}

export async function GET() {
  try {
    const ctx = await requireApiContext({ manage: true });
    return ok({ report: await central(ctx.org.id, "ver") });
  } catch (e) {
    return fail(e);
  }
}

const Body = z.discriminatedUnion("action", [
  z.object({ action: z.literal("horario"), hora: z.string().regex(/^\d{1,2}:\d{2}$/, "Horário inválido. Use 14:00.") }),
  z.object({ action: z.literal("auto"), ligado: z.boolean() }),
  z.object({ action: z.literal("previa") }),
]);

export async function POST(req: Request) {
  try {
    const ctx = await requireApiContext({ manage: true });
    const b = Body.parse(await readJson(req, 1000));
    const hora = b.action === "horario" ? b.hora : b.action === "auto" ? b.ligado : undefined;
    const res = await central(ctx.org.id, b.action, hora);
    return ok({ report: b.action === "previa" ? await central(ctx.org.id, "ver") : res, sent: b.action === "previa" ? res : undefined });
  } catch (e) {
    return fail(e);
  }
}
