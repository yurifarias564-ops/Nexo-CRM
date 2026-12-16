import "server-only";
import { supabaseAdmin } from "@/lib/supabase/admin";
import { envOptional } from "@/lib/env";
import { loadChannel, sendTextVia } from "@/lib/whatsapp";
import { logError } from "./errors";
import { emergencyPhone, OpsConfigError, parseOpsSettings, type OpsSettings } from "./config";

export type { OpsSettings } from "./config";
export { OpsConfigError } from "./config";

/**
 * Lê a configuração da Central. Falha de leitura NUNCA vira configuração padrão:
 * lança OpsConfigError, e quem chamou registra a ocorrência e avisa pela rota de emergência.
 * `select("*")` mantém a leitura compatível antes e depois da migração nova.
 */
export async function opsSettings(): Promise<OpsSettings> {
  const { data, error } = await supabaseAdmin().from("ops_settings").select("*").eq("id", true).maybeSingle();
  if (error) throw new OpsConfigError(`não foi possível ler a configuração da Central: ${error.message}`);
  return parseOpsSettings(data);
}

/** Pode publicar nível 1 sozinho? Só se o dono ligou e já passou o período de observação. */
export function autoPublishAllowed(s: OpsSettings): boolean {
  return s.auto_publish_level1 && new Date(s.auto_publish_after).getTime() <= Date.now();
}

async function channelFor(id: string | null): Promise<string | null> {
  if (id) return id;
  const { data, error } = await supabaseAdmin().from("platform_settings").select("billing_channel_id").eq("id", true).maybeSingle();
  if (error) throw new Error(`não foi possível ler o canal da plataforma: ${error.message}`);
  return (data?.billing_channel_id as string | null) ?? null;
}

/**
 * Rota de emergência: usada SÓ quando a configuração não carrega. Número vem da variável de
 * ambiente OPS_ALERT_PHONE_EMERGENCIA (nunca de um valor padrão) e a mensagem diz que é emergência.
 */
export async function sendEmergencyAlert(text: string): Promise<boolean> {
  const phone = emergencyPhone(envOptional("OPS_ALERT_PHONE_EMERGENCIA"));
  if (!phone) {
    logError("ops alerta", new Error("Configuração da Central ilegível e OPS_ALERT_PHONE_EMERGENCIA não definido: alerta não enviado"));
    return false;
  }
  try {
    const channelId = await channelFor(null);
    if (!channelId) throw new Error("sem canal da plataforma para a rota de emergência");
    await sendTextVia(await loadChannel(channelId), phone, `🚨 *ROTA DE EMERGÊNCIA — a configuração da Central não carregou*\n${text}`.slice(0, 3500));
    return true;
  } catch (e) {
    logError("ops alerta emergência", e);
    return false;
  }
}

/** Alerta administrativo pelo WhatsApp da plataforma (canal escolhido ou o da cobrança de parceiros). */
export async function sendAlert(text: string): Promise<boolean> {
  let s: OpsSettings;
  try {
    s = await opsSettings();
  } catch (e) {
    logError("ops configuração", e);
    return sendEmergencyAlert(`${(e as Error).message}\n\nAlerta que não pôde sair pela rota normal:\n${text}`);
  }
  if (!s.enabled || !s.alert_phone) return false; // desligado ou número não configurado (estado explícito, visível na Central)
  try {
    const channelId = await channelFor(s.alert_channel_id);
    if (!channelId) return false;
    await sendTextVia(await loadChannel(channelId), s.alert_phone, text.slice(0, 3500));
    return true;
  } catch (e) {
    logError("ops alerta", e);
    return false;
  }
}

/**
 * Configuração ilegível: abre (ou atualiza) a ocorrência crítica "config.ops" direto na tabela
 * e avisa pela rota de emergência, no máximo a cada 1 h.
 */
export async function reportConfigFailure(err: unknown) {
  const db = supabaseAdmin();
  const message = (err as Error)?.message?.slice(0, 1500) ?? "erro desconhecido";
  const fp = "check:config.ops";
  try {
    const { data: cur } = await db.from("ops_incidents").select("id, occurrences, last_alert_at").eq("fingerprint", fp).not("status", "in", "(resolvido,ignorado)").maybeSingle();
    const now = new Date().toISOString();
    let id = cur?.id as string | undefined;
    if (cur) await db.from("ops_incidents").update({ last_seen: now, occurrences: (cur.occurrences as number) + 1, ok_streak: 0, message }).eq("id", cur.id);
    else {
      const { data } = await db.from("ops_incidents").insert({ fingerprint: fp, component: "Central de Autonomia", check_key: "config.ops", title: "Configuração da Central não pôde ser carregada", message, severity: "critica", level: 3 }).select("id").single();
      id = data?.id as string | undefined;
    }
    const late = !cur?.last_alert_at || Date.now() - new Date(cur.last_alert_at as string).getTime() > 3600_000;
    if (late && (await sendEmergencyAlert(`*O quê:* configuração da Central ilegível\n*Detalhe:* ${message}\nAlertas normais e investigações estão parados até isso ser resolvido.`)) && id) {
      await db.from("ops_incidents").update({ last_alert_at: now }).eq("id", id);
    }
  } catch (e) {
    logError("ops configuração", e);
  }
}

const SEV_ICON: Record<string, string> = { baixa: "🔵", media: "🟡", alta: "🟠", critica: "🔴" };

export function incidentAlert(i: { title: string; component: string; severity: string; message?: string | null; synthetic?: boolean }, extra: string[] = []): string {
  return [
    `${SEV_ICON[i.severity] ?? "⚠️"} *Nexo CRM — ${i.synthetic ? "TESTE: " : ""}problema detectado*`,
    `*O quê:* ${i.title}`,
    `*Onde:* ${i.component}`,
    `*Gravidade:* ${i.severity}`,
    i.message ? `*Detalhe:* ${i.message}` : "",
    ...extra,
  ].filter(Boolean).join("\n");
}
