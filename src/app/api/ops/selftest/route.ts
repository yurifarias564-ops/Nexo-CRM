import { z } from "zod";
import { fail, ok, readJson } from "@/lib/http";
import { requireHouse } from "@/lib/platform/partners";
import { supabaseAdmin } from "@/lib/supabase/admin";
import { fingerprint } from "@/lib/ops/shared";
import { runMonitor } from "@/lib/ops/monitor";
import { sendAlert } from "@/lib/ops/alerts";
import { verifyOpsToken } from "@/lib/ops/github";

export const runtime = "nodejs";
export const maxDuration = 120;

const Body = z.object({ kind: z.enum(["falha", "alerta", "ensaio", "encerrar_ensaio", "token"]) });

/**
 * Teste controlado: "falha" grava 3 erros sintéticos (sem tocar em dados reais) e roda o monitor na hora,
 * que abre um incidente marcado como TESTE e avisa no WhatsApp. "alerta" só manda uma mensagem de teste.
 */
export async function POST(req: Request) {
  try {
    const ctx = await requireHouse();
    const { kind } = Body.parse(await readJson(req, 200));
    const db = supabaseAdmin();
    if (kind === "token") {
      // Testa as permissões reais do OPS_GITHUB_TOKEN com chamadas sem efeito (corpos inválidos)
      const report = await verifyOpsToken(true);
      await db.from("ops_actions").insert({ action: "token_verificado", actor_id: ctx.userId, details: report ? { ok: report.ok, problemas: report.problems } : { configurado: false } });
      return ok({ configured: Boolean(report), report });
    }
    if (kind === "alerta") {
      const sent = await sendAlert("🧪 *Nexo CRM — teste de alerta*\nSe você recebeu esta mensagem, os alertas da Central de Autonomia estão funcionando.");
      return ok({ sent });
    }
    if (kind === "ensaio" || kind === "encerrar_ensaio") {
      // Ensaio completo: liga por 24 h a checagem da função isolada src/lib/ensaio/ensaio.ts (sem uso no CRM).
      // O monitor abre a ocorrência de ENSAIO; a investigação só começa quando o dono clicar.
      const until = kind === "ensaio" ? new Date(Date.now() + 24 * 3600_000).toISOString() : null;
      await db.from("ops_settings").update({ rehearsal_until: until }).eq("id", true);
      await db.from("ops_actions").insert({ action: kind === "ensaio" ? "ensaio_iniciado" : "ensaio_encerrado", actor_id: ctx.userId, details: { ate: until } });
      const monitor = await runMonitor();
      const { data: inc } = await db.from("ops_incidents").select("id, status, severity, title").eq("fingerprint", "check:ensaio.soma").not("status", "in", "(resolvido,ignorado)").maybeSingle();
      return ok({ monitor, incident: inc });
    }
    const source = "teste controlado";
    const message = "Falha controlada da Central de Autonomia (teste: nenhum dado real envolvido)";
    const fp = fingerprint(source, message);
    await db.from("ops_errors").insert([0, 1, 2].map(() => ({ source, fingerprint: fp, message, context: { teste: true }, synthetic: true })));
    await db.from("ops_actions").insert({ action: "teste_controlado", actor_id: ctx.userId, details: { fingerprint: fp } });
    const monitor = await runMonitor();
    const { data: inc } = await db.from("ops_incidents").select("id, status, severity, title").eq("fingerprint", `erro:${fp}`).not("status", "in", "(resolvido,ignorado)").maybeSingle();
    return ok({ monitor, incident: inc });
  } catch (e) {
    return fail(e);
  }
}
