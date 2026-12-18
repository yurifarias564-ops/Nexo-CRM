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
  return v.replace(/\/+$/, "");
}

/** Chave pública (anon) do projeto Supabase deste ambiente. Erro claro se faltar. */
export function supabaseAnonKey(): string {
  return obrigatoria("NEXT_PUBLIC_SUPABASE_ANON_KEY", process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY);
}
