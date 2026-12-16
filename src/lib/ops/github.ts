import "server-only";
import { envOptional } from "@/lib/env";

// Acesso ao GitHub para disparar o workflow de correção, aprovar (merge) e fechar PRs.
// Token: OPS_GITHUB_TOKEN (fine-grained, só este repositório: Contents e Pull requests = leitura e escrita).

export function githubRepo(): string {
  return envOptional("OPS_GITHUB_REPO", "yurifarias564-ops/Nexo-CRM");
}

export function githubConfigured(): boolean {
  return Boolean(envOptional("OPS_GITHUB_TOKEN"));
}

async function gh(path: string, init: RequestInit = {}) {
  const token = envOptional("OPS_GITHUB_TOKEN");
  if (!token) throw new Error("OPS_GITHUB_TOKEN não configurado na Vercel");
  const res = await fetch(`https://api.github.com/repos/${githubRepo()}${path}`, {
    ...init,
    headers: { Authorization: `Bearer ${token}`, Accept: "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json", ...(init.headers ?? {}) },
    signal: AbortSignal.timeout(20_000),
  });
  const text = await res.text();
  if (!res.ok) throw new Error(`GitHub ${res.status}: ${text.slice(0, 300)}`);
  return text ? JSON.parse(text) : null;
}

/** Dispara um workflow por repository_dispatch (máx. 10 chaves em client_payload). */
export async function dispatch(eventType: "ops-investigate" | "ops-rollback", payload: Record<string, unknown>) {
  await gh("/dispatches", { method: "POST", body: JSON.stringify({ event_type: eventType, client_payload: payload }) });
}

export async function mergePr(prNumber: number, title: string): Promise<string> {
  const pr = await gh(`/pulls/${prNumber}`);
  if (pr.state !== "open") throw new Error("O PR não está mais aberto");
  if (pr.mergeable === false) throw new Error("O PR tem conflito com a main: rode a investigação de novo");
  const r = await gh(`/pulls/${prNumber}/merge`, { method: "PUT", body: JSON.stringify({ merge_method: "squash", commit_title: title.slice(0, 200), sha: pr.head.sha }) });
  return r.sha as string;
}

export async function closePr(prNumber: number, comment: string) {
  await gh(`/issues/${prNumber}/comments`, { method: "POST", body: JSON.stringify({ body: comment }) }).catch(() => {});
  await gh(`/pulls/${prNumber}`, { method: "PATCH", body: JSON.stringify({ state: "closed" }) });
}
