import "server-only";
import { supabaseAdmin } from "@/lib/supabase/admin";
import { loadChannel, sendTextVia } from "@/lib/whatsapp";
import { logError } from "./errors";

export interface OpsSettings {
  enabled: boolean;
  alert_phone: string | null;
  alert_channel_id: string | null;
  auto_publish_level1: boolean;
  auto_publish_after: string;
  max_investigations_per_day: number;
  rehearsal_until?: string | null;
}

export async function opsSettings(): Promise<OpsSettings> {
  const { data } = await supabaseAdmin().from("ops_settings").select("enabled, alert_phone, alert_channel_id, auto_publish_level1, auto_publish_after, max_investigations_per_day, rehearsal_until").eq("id", true).maybeSingle();
  return (data as OpsSettings | null) ?? { enabled: true, alert_phone: null, alert_channel_id: null, auto_publish_level1: false, auto_publish_after: new Date(Date.now() + 30 * 864e5).toISOString(), max_investigations_per_day: 3 };
}

/** Pode publicar nível 1 sozinho? Só se o dono ligou e já passou o período de observação. */
export function autoPublishAllowed(s: OpsSettings): boolean {
  return s.auto_publish_level1 && new Date(s.auto_publish_after).getTime() <= Date.now();
}

/** Alerta administrativo pelo WhatsApp da plataforma (canal escolhido ou o da cobrança de parceiros). */
export async function sendAlert(text: string): Promise<boolean> {
  try {
    const s = await opsSettings();
    if (!s.enabled || !s.alert_phone) return false;
    let channelId = s.alert_channel_id;
    if (!channelId) {
      const { data } = await supabaseAdmin().from("platform_settings").select("billing_channel_id").eq("id", true).maybeSingle();
      channelId = (data?.billing_channel_id as string | null) ?? null;
    }
    if (!channelId) return false;
    const ch = await loadChannel(channelId);
    await sendTextVia(ch, s.alert_phone, text.slice(0, 3500));
    return true;
  } catch (e) {
    logError("ops alerta", e);
    return false;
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
