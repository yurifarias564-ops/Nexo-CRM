import { z } from "zod";
import { fail, ok, readJson } from "@/lib/http";
import { requireHouse } from "@/lib/platform/partners";
import { approve, cancelRollback, confirmRollback, reject, requestRollback } from "@/lib/ops/investigate";

export const runtime = "nodejs";
export const maxDuration = 60;

const Body = z.object({ action: z.enum(["aprovar", "rejeitar", "solicitar_reversao", "confirmar_reversao", "cancelar_reversao"]) });

/**
 * Decisão do dono sobre uma correção. Publicar = pedir ao GitHub (o merge é feito pelo workflow,
 * sujeito à proteção da main). Reverter tem DOIS passos: solicitar (mostra o que será revertido)
 * e confirmar (só aqui o workflow é disparado).
 */
export async function POST(req: Request, { params }: { params: Promise<{ id: string }> }) {
  try {
    const ctx = await requireHouse();
    const { id } = await params;
    const { action } = Body.parse(await readJson(req, 500));
    if (action === "aprovar") return ok(await approve(id, ctx.userId));
    if (action === "rejeitar") { await reject(id, ctx.userId); return ok({ ok: true }); }
    if (action === "solicitar_reversao") return ok(await requestRollback(id, ctx.userId));
    if (action === "confirmar_reversao") { await confirmRollback(id, ctx.userId); return ok({ ok: true }); }
    await cancelRollback(id, ctx.userId);
    return ok({ ok: true });
  } catch (e) {
    return fail(e);
  }
}
