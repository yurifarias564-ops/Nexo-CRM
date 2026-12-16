import "server-only";
import { envOptional } from "@/lib/env";

// A Central só DISPARA workflows na main. Não lê nem altera PRs, não faz merge e não tem acesso ao código.
// Token: OPS_GITHUB_TOKEN — fine-grained, só este repositório, permissão única "Actions: Read and write".
// Quem age (abrir PR, merge, fechar, reverter) são os workflows, que antes perguntam à Central (OIDC)
// e passam pela proteção da main como qualquer outro.

export const OPS_WORKFLOWS = { investigar: "ops-autofix.yml", publicar: "ops-publicar.yml", reverter: "ops-rollback.yml" } as const;

export function githubRepo(): string {
  return envOptional("OPS_GITHUB_REPO", "yurifarias564-ops/Nexo-CRM");
}

export function githubConfigured(): boolean {
  return Boolean(envOptional("OPS_GITHUB_TOKEN"));
}

export class GithubError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

/**
 * Dispara um workflow na main com o único dado que ele recebe de fora: o ID da investigação
 * (e, no ops-publicar, a ação). Tudo o mais o workflow pergunta à Central.
 */
export async function dispatchWorkflow(file: (typeof OPS_WORKFLOWS)[keyof typeof OPS_WORKFLOWS], inputs: Record<string, string>) {
  const token = envOptional("OPS_GITHUB_TOKEN");
  if (!token) throw new Error("OPS_GITHUB_TOKEN não configurado na Vercel");
  const res = await fetch(`https://api.github.com/repos/${githubRepo()}/actions/workflows/${file}/dispatches`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, Accept: "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json" },
    body: JSON.stringify({ ref: "main", inputs }),
    signal: AbortSignal.timeout(20_000),
  });
  if (!res.ok) {
    const text = await res.text();
    let msg = text.slice(0, 300);
    try { msg = (JSON.parse(text) as { message?: string }).message ?? msg; } catch { /* texto puro */ }
    throw new GithubError(res.status, msg);
  }
}
