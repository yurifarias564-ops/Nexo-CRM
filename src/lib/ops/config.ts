// Leitura da configuração da Central SEM valores padrão silenciosos (testado em tests/unit.test.ts).
// Se a linha não existir ou vier incompleta, é erro explícito: quem chamou decide como avisar.

export interface OpsSettings {
  enabled: boolean;
  alert_phone: string | null;
  alert_channel_id: string | null;
  auto_publish_level1: boolean;
  auto_publish_after: string;
  max_investigations_per_day: number;
  rehearsal_until: string | null;
}

export class OpsConfigError extends Error {
  constructor(message: string) { super(message); this.name = "OpsConfigError"; }
}

/**
 * Valida a linha lida de ops_settings. Campos novos (de migrações posteriores) são opcionais;
 * os essenciais precisam existir e ter o tipo certo. Um número de alerta vazio é uma
 * configuração válida ("ainda não configurado"), mas nunca é substituído por outro.
 */
export function parseOpsSettings(row: unknown): OpsSettings {
  if (!row || typeof row !== "object") throw new OpsConfigError("a linha de configuração da Central não existe");
  const r = row as Record<string, unknown>;
  const problems: string[] = [];
  if (typeof r.enabled !== "boolean") problems.push("enabled");
  if (typeof r.auto_publish_level1 !== "boolean") problems.push("auto_publish_level1");
  if (typeof r.auto_publish_after !== "string" || Number.isNaN(Date.parse(r.auto_publish_after))) problems.push("auto_publish_after");
  if (!Number.isInteger(r.max_investigations_per_day)) problems.push("max_investigations_per_day");
  if (r.alert_phone != null && (typeof r.alert_phone !== "string" || !/^\d{10,15}$/.test(r.alert_phone))) problems.push("alert_phone");
  if (r.alert_channel_id != null && typeof r.alert_channel_id !== "string") problems.push("alert_channel_id");
  if (problems.length) throw new OpsConfigError(`configuração da Central inválida: ${problems.join(", ")}`);
  return {
    enabled: r.enabled as boolean,
    alert_phone: (r.alert_phone as string | null) ?? null,
    alert_channel_id: (r.alert_channel_id as string | null) ?? null,
    auto_publish_level1: r.auto_publish_level1 as boolean,
    auto_publish_after: r.auto_publish_after as string,
    max_investigations_per_day: r.max_investigations_per_day as number,
    rehearsal_until: typeof r.rehearsal_until === "string" ? r.rehearsal_until : null,
  };
}

/** Número da rota de emergência (variável de ambiente explícita) — só usado se a configuração não carregar. */
export function emergencyPhone(raw: string | undefined): string | null {
  const v = (raw ?? "").replace(/\D/g, "");
  return /^\d{10,15}$/.test(v) ? v : null;
}
