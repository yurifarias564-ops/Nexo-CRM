import "server-only";
import { envOptional } from "@/lib/env";

// Acesso ao GitHub para disparar os workflows, conferir e fazer o merge de PRs.
// Token: OPS_GITHUB_TOKEN (fine-grained, só este repositório: Contents e Pull requests = leitura e escrita).
// A proteção da main (PR + CI obrigatória, sem exceção para admins) vale para ele também.

export function githubRepo(): string {
  return envOptional("OPS_GITHUB_REPO", "yurifarias564-ops/Nexo-CRM");
}

export function githubConfigured(): boolean {
  return Boolean(envOptional("OPS_GITHUB_TOKEN"));
}

export class GithubError extends Error {
  constructor(public status: number, message: string) { super(message); }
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
  if (!res.ok) {
    let msg = text.slice(0, 300);
    try { msg = (JSON.parse(text) as { message?: string }).message ?? msg; } catch { /* texto puro */ }
    throw new GithubError(res.status, msg);
  }
  return text ? JSON.parse(text) : null;
}

/** Dispara um workflow por repository_dispatch (máx. 10 chaves em client_payload). */
export async function dispatch(eventType: "ops-investigate" | "ops-rollback", payload: Record<string, unknown>) {
  await gh("/dispatches", { method: "POST", body: JSON.stringify({ event_type: eventType, client_payload: payload }) });
}

export interface PrInfo { state: string; merged: boolean; baseRef: string; headSha: string; headRef: string }

export async function getPr(prNumber: number): Promise<PrInfo> {
  const pr = await gh(`/pulls/${prNumber}`);
  return { state: pr.state, merged: Boolean(pr.merged), baseRef: pr.base.ref, headSha: pr.head.sha, headRef: pr.head.ref };
}

export async function getPrFiles(prNumber: number): Promise<string[]> {
  const files = (await gh(`/pulls/${prNumber}/files?per_page=100`)) as { filename: string }[];
  return files.map((f) => f.filename).sort();
}

/**
 * Merge preso ao SHA testado: o GitHub recusa se o head do PR não for exatamente `sha`.
 * A proteção da main ainda exige a CI "testes" aprovada neste mesmo commit.
 */
export async function mergePrAtSha(prNumber: number, sha: string, title: string): Promise<string> {
  const r = await gh(`/pulls/${prNumber}/merge`, { method: "PUT", body: JSON.stringify({ merge_method: "squash", commit_title: title.slice(0, 200), sha }) });
  return r.sha as string;
}

export async function closePr(prNumber: number, comment: string) {
  await gh(`/issues/${prNumber}/comments`, { method: "POST", body: JSON.stringify({ body: comment }) }).catch(() => {});
  await gh(`/pulls/${prNumber}`, { method: "PATCH", body: JSON.stringify({ state: "closed" }) });
}
