import "server-only";
import { after } from "next/server";
import { supabaseAdmin } from "@/lib/supabase/admin";
import { fingerprint, sanitize } from "./shared";

const recent = new Map<string, number>();

/**
 * Registra um erro para a Central de Autonomia (e continua mandando para o log da Vercel).
 * Nunca lança erro e nunca grava dados de cliente (o texto é limpo antes).
 */
export function logError(source: string, err: unknown, context: Record<string, string | number | boolean | null> = {}): void {
  console.error(`[${source}]`, err);
  try {
    const e = err as { message?: string; stack?: string; code?: string };
    const message = sanitize(typeof err === "string" ? err : e?.message || String(err), 1000) || "erro sem mensagem";
    const fp = fingerprint(source, message);
    const now = Date.now();
    if ((recent.get(fp) ?? 0) > now - 5_000) return; // enxurrada do mesmo erro: 1 a cada 5 s por instância
    recent.set(fp, now);
    if (recent.size > 500) recent.clear();
    const ctx: Record<string, string | number | boolean | null> = {};
    for (const [k, v] of Object.entries(context).slice(0, 10)) ctx[k] = typeof v === "string" ? sanitize(v, 200) : v;
    if (e?.code) ctx.code = sanitize(String(e.code), 40);
    const p = Promise.resolve(supabaseAdmin().from("ops_errors")
      .insert({ source: source.slice(0, 80), fingerprint: fp, message, stack: e?.stack ? sanitize(e.stack, 4000) : null, context: ctx }))
      .then(({ error }) => { if (error) console.error("[ops] falha ao registrar erro", error.message); }, () => {});
    // Garante a gravação mesmo depois da resposta (fora de uma requisição, só dispara)
    try { after(p); } catch { void p; }
  } catch {
    /* registrar erro nunca pode derrubar quem chamou */
  }
}
