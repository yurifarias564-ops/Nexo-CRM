import { requireApiContext } from "@/lib/auth";
import { fail, HttpError, ok, readJson } from "@/lib/http";
import { supabaseAdmin } from "@/lib/supabase/admin";
import { envOptional } from "@/lib/env";
import { KEY_ENV, MODELS, type AiProvider } from "@/lib/ai/llm";
import { loadReader } from "@/lib/ai/reader";
import { ReaderSettings } from "@/lib/ai/reader-shared";

export const runtime = "nodejs";

async function hasKey(orgId: string, p: AiProvider) {
  const { data } = await supabaseAdmin().from("ai_agent_secrets").select("provider").eq("organization_id", orgId).eq("provider", p).maybeSingle();
  return Boolean(data) || Boolean(envOptional(KEY_ENV[p]));
}

/** Configuração da leitura automática de conversas. */
export async function GET() {
  try {
    const ctx = await requireApiContext({ manage: true });
    const settings = await loadReader(ctx.org.id);
    const [gemini, groq, claude] = await Promise.all((["gemini", "groq", "claude"] as const).map((p) => hasKey(ctx.org.id, p)));
    return ok({ settings, keys: { gemini, groq, claude }, models: MODELS });
  } catch (e) {
    return fail(e);
  }
}

export async function PUT(req: Request) {
  try {
    const ctx = await requireApiContext({ manage: true });
    const s = ReaderSettings.parse(await readJson(req, 20_000));
    if (s.enabled && !(await hasKey(ctx.org.id, s.provider))) throw new HttpError(422, "Cadastre a chave da IA escolhida (Agente de IA → Configuração) antes de ligar a leitura.");
    if (s.model && !MODELS[s.provider].some((m) => m.id === s.model)) throw new HttpError(422, "Modelo inválido");
    const ids = Object.values(s.rules.situations).map((x) => x.stage_id).filter((x): x is string => Boolean(x));
    const db = supabaseAdmin();
    if (ids.length) {
      const { data } = await db.from("stages").select("id").eq("organization_id", ctx.org.id).in("id", ids);
      if ((data ?? []).length !== new Set(ids).size) throw new HttpError(422, "Etapa inválida");
    }
    const { error } = await db.from("ai_reader_settings").upsert({ organization_id: ctx.org.id, ...s, updated_by: ctx.userId, updated_at: new Date().toISOString() });
    if (error) throw error;
    return ok({ settings: await loadReader(ctx.org.id) });
  } catch (e) {
    return fail(e);
  }
}
