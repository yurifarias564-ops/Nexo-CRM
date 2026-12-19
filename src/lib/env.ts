import "server-only";
import { resolveAppUrl } from "@/lib/app-url";

export { AppUrlConfigError } from "@/lib/app-url";

/** Lê variável de ambiente obrigatória no servidor, com erro claro se faltar. */
export function env(name: string): string {
  const v = process.env[name];
  if (!v || !v.trim()) throw new Error(`Variável de ambiente ausente: ${name}`);
  return v.trim();
}

export function envOptional(name: string, fallback = ""): string {
  return process.env[name]?.trim() || fallback;
}

/**
 * Endereço público deste ambiente, sem barra no final. Regras em `@/lib/app-url`:
 * fora de Production exige NEXT_PUBLIC_APP_URL válida e diferente do domínio de produção;
 * nunca usa produção como alternativa. Lança AppUrlConfigError quando falta configuração.
 */
export function appUrl(): string {
  return resolveAppUrl(process.env);
}
