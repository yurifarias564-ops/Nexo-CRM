// Endereço público do app (base de todos os links absolutos: callbacks de OAuth,
// convites, webhooks registrados em provedores, links enviados por WhatsApp e e-mail).
//
// Regra de isolamento entre ambientes:
// - Production (VERCEL_ENV=production): usa NEXT_PUBLIC_APP_URL; se ela não existir, usa o
//   domínio de produção informado pela própria Vercel (VERCEL_PROJECT_PRODUCTION_URL).
//   Esse domínio só é aceito dentro de Production.
// - Qualquer outro ambiente (Preview, Development, máquina local, CI): NEXT_PUBLIC_APP_URL é
//   obrigatória. Se faltar, ou se apontar para o domínio de produção, dá erro explícito.
//   Nunca há valor padrão nem alternativa de produção.
//
// Sem dependências do servidor para poder ser testado com ambientes fictícios.

export class AppUrlConfigError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "AppUrlConfigError";
  }
}

type Env = Record<string, string | undefined>;

const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);

/** Nome do ambiente para mensagens de erro (nunca mostra valores). */
function ambiente(e: Env): string {
  const v = (e.VERCEL_ENV ?? "").trim();
  if (v) return v;
  return e.VERCEL === "1" ? "vercel (sem VERCEL_ENV)" : "local";
}

/** Host do domínio de produção que a Vercel informa (sem protocolo), em minúsculas. */
function hostDeProducao(e: Env): string {
  const raw = (e.VERCEL_PROJECT_PRODUCTION_URL ?? "").trim().toLowerCase();
  if (!raw) return "";
  try {
    return new URL(raw.includes("://") ? raw : `https://${raw}`).host;
  } catch {
    return "";
  }
}

/** Valida NEXT_PUBLIC_APP_URL: URL absoluta, sem caminho, https (http só para localhost fora da Vercel). */
function validar(valor: string, e: Env): string {
  let u: URL;
  try {
    u = new URL(valor);
  } catch {
    throw new AppUrlConfigError("NEXT_PUBLIC_APP_URL inválida: não é uma URL absoluta (ex.: https://app.seudominio.com).");
  }
  if (u.username || u.password) throw new AppUrlConfigError("NEXT_PUBLIC_APP_URL inválida: não pode conter usuário ou senha.");
  if ((u.pathname && u.pathname !== "/") || u.search || u.hash) {
    throw new AppUrlConfigError("NEXT_PUBLIC_APP_URL inválida: use só o domínio, sem caminho, parâmetros ou âncora.");
  }
  const local = LOCAL_HOSTS.has(u.hostname);
  const naVercel = e.VERCEL === "1" || !!(e.VERCEL_ENV ?? "").trim();
  if (u.protocol === "https:") return u.origin;
  if (u.protocol === "http:" && local && !naVercel) return u.origin;
  throw new AppUrlConfigError("NEXT_PUBLIC_APP_URL inválida: precisa usar https (http só para localhost na máquina local).");
}

/** Resolve o endereço público do app para o ambiente informado. Lança AppUrlConfigError se não houver configuração válida. */
export function resolveAppUrl(e: Env): string {
  const explicita = (e.NEXT_PUBLIC_APP_URL ?? "").trim();
  const prodHost = hostDeProducao(e);
  const producao = (e.VERCEL_ENV ?? "").trim() === "production";

  if (producao) {
    if (explicita) return validar(explicita, e);
    if (prodHost) return `https://${prodHost}`;
    throw new AppUrlConfigError("Endereço do app ausente em Production: defina NEXT_PUBLIC_APP_URL.");
  }

  if (!explicita) {
    throw new AppUrlConfigError(
      `Endereço do app ausente neste ambiente (${ambiente(e)}): defina NEXT_PUBLIC_APP_URL. O domínio de produção nunca é usado como alternativa.`,
    );
  }
  const url = validar(explicita, e);
  if (prodHost && new URL(url).host === prodHost) {
    throw new AppUrlConfigError(
      `NEXT_PUBLIC_APP_URL aponta para o domínio de produção, mas este ambiente (${ambiente(e)}) não é Production. Use o endereço deste ambiente.`,
    );
  }
  return url;
}
