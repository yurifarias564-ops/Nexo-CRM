// Endereço e chave pública do Supabase: vêm SÓ das variáveis de ambiente
// NEXT_PUBLIC_SUPABASE_URL e NEXT_PUBLIC_SUPABASE_ANON_KEY (o Next as embute no build).
// Sem valor padrão de propósito: um ambiente sem essas variáveis (por exemplo, uma prévia
// da Vercel) falha com um erro claro em vez de se conectar ao banco de produção.
// A chave "anon" é pública por natureza, mas as mensagens de erro nunca mostram valores.

export class SupabaseConfigError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "SupabaseConfigError";
  }
}

// Projetos Supabase de PRODUÇÃO. A lista serve só para RECUSAR (nunca como valor padrão):
// no servidor, fora de Production, o app se recusa a usar esses projetos. Assim uma Preview
// ou máquina local configurada por engano com o banco de produção para com erro claro.
const SUPABASE_DE_PRODUCAO = new Set(["dlakphxtrmqbvtdohuqp"]);

/** true em Preview/Development da Vercel, na máquina local e no CI; false em Production. */
export function foraDeProduction(e: Record<string, string | undefined> = process.env): boolean {
  const stage = (e.VERCEL_ENV ?? "").trim();
  if (stage === "production") return false;
  if (stage) return true;
  // Na Vercel sem VERCEL_ENV não bloqueia (não derruba Production); fora da Vercel bloqueia.
  return e.VERCEL !== "1";
}

function obrigatoria(nome: string, valor: string | undefined): string {
  const v = (valor ?? "").trim();
  if (!v) throw new SupabaseConfigError(`Configuração do Supabase ausente: defina ${nome} neste ambiente.`);
  return v;
}

/** URL do projeto Supabase deste ambiente (https). Erro claro se faltar ou for inválida. */
export function supabaseUrl(): string {
  const v = obrigatoria("NEXT_PUBLIC_SUPABASE_URL", process.env.NEXT_PUBLIC_SUPABASE_URL);
  let u: URL;
  try {
    u = new URL(v);
  } catch {
    throw new SupabaseConfigError("Configuração do Supabase inválida: NEXT_PUBLIC_SUPABASE_URL não é uma URL.");
  }
  if (u.protocol !== "https:") throw new SupabaseConfigError("Configuração do Supabase inválida: NEXT_PUBLIC_SUPABASE_URL precisa usar https.");
  const ref = u.hostname.toLowerCase().endsWith(".supabase.co") ? (u.hostname.toLowerCase().split(".")[0] ?? "") : "";
  if (typeof window === "undefined" && foraDeProduction() && SUPABASE_DE_PRODUCAO.has(ref)) {
    throw new SupabaseConfigError("Configuração do Supabase recusada: este ambiente não é Production e NEXT_PUBLIC_SUPABASE_URL aponta para o banco de produção. Use o projeto Supabase deste ambiente.");
  }
  return v.replace(/\/+$/, "");
}

/** Chave pública (anon) do projeto Supabase deste ambiente. Erro claro se faltar. */
export function supabaseAnonKey(): string {
  return obrigatoria("NEXT_PUBLIC_SUPABASE_ANON_KEY", process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY);
}
