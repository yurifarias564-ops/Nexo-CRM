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

// ---------------------------------------------------------------------------------------------
// Verificação real das permissões do OPS_GITHUB_TOKEN (sem efeito: corpos inválidos de propósito).
// O GitHub confere a permissão ANTES de validar o corpo: 403/404 = sem permissão; 422 = tem
// permissão (chegou à validação). Nenhuma chamada abaixo consegue criar ou alterar nada.
// ---------------------------------------------------------------------------------------------

export interface TokenProbe { key: string; label: string; method: "GET" | "POST"; path: string; body?: unknown; must: "allow" | "deny" }

export const TOKEN_PROBES: TokenProbe[] = [
  { key: "actions", label: "disparar workflows (Actions: write)", method: "POST", path: "/actions/workflows/ci.yml/dispatches", body: { ref: "refs/heads/__sonda_permissao_inexistente__" }, must: "allow" },
  { key: "contents", label: "escrever código (Contents: write)", method: "POST", path: "/git/blobs", body: {}, must: "deny" },
  { key: "pulls", label: "abrir/mesclar PR (Pull requests: write)", method: "POST", path: "/pulls", body: {}, must: "deny" },
  { key: "statuses", label: "marcar status de commit (Commit statuses: write)", method: "POST", path: `/statuses/${"0".repeat(40)}`, body: {}, must: "deny" },
  { key: "admin", label: "ler/alterar a proteção (Administration)", method: "GET", path: "/branches/main/protection", must: "deny" },
  { key: "secrets", label: "ler segredos (Secrets)", method: "GET", path: "/actions/secrets", must: "deny" },
  { key: "variables", label: "ler variáveis (Variables)", method: "GET", path: "/actions/variables", must: "deny" },
];

export type ProbeVerdict = "permitido" | "negado" | "inconclusivo" | "token_invalido";

/** Interpreta a resposta de uma sonda (puro, testado). */
export function probeVerdict(p: Pick<TokenProbe, "method">, status: number): ProbeVerdict {
  if (status === 401) return "token_invalido";
  if (status === 403 || status === 404) return "negado";
  if (p.method === "GET" ? status === 200 : status === 422) return "permitido";
  return "inconclusivo";
}

export interface TokenReport { ok: boolean; problems: string[]; results: { key: string; label: string; status: number; verdict: ProbeVerdict }[] }

/** Junta os resultados: ok só se tudo que deve ser negado foi negado e o disparo de workflow é permitido. */
export function judgeToken(results: { key: string; label: string; status: number }[]): TokenReport {
  const out = results.map((r) => {
    const p = TOKEN_PROBES.find((x) => x.key === r.key)!;
    return { ...r, verdict: probeVerdict(p, r.status) };
  });
  const problems: string[] = [];
  for (const r of out) {
    const p = TOKEN_PROBES.find((x) => x.key === r.key)!;
    if (r.verdict === "token_invalido") problems.push("token inválido ou expirado");
    else if (r.verdict === "inconclusivo") problems.push(`resposta inesperada (${r.status}) ao testar: ${r.label}`);
    else if (p.must === "deny" && r.verdict === "permitido") problems.push(`o token PODE ${r.label} — deveria ser negado`);
    else if (p.must === "allow" && r.verdict === "negado") problems.push(`o token NÃO consegue ${r.label}`);
  }
  return { ok: problems.length === 0, problems: [...new Set(problems)], results: out };
}

let tokenCache: { at: number; report: TokenReport } | null = null;

export async function verifyOpsToken(force = false): Promise<TokenReport | null> {
  const token = envOptional("OPS_GITHUB_TOKEN");
  if (!token) return null;
  if (!force && tokenCache && Date.now() - tokenCache.at < 3600_000) return tokenCache.report;
  const results = [];
  for (const p of TOKEN_PROBES) {
    const res = await fetch(`https://api.github.com/repos/${githubRepo()}${p.path}`, {
      method: p.method,
      headers: { Authorization: `Bearer ${token}`, Accept: "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json" },
      body: p.body === undefined ? undefined : JSON.stringify(p.body),
      signal: AbortSignal.timeout(15_000),
    }).catch(() => null);
    results.push({ key: p.key, label: p.label, status: res?.status ?? 0 });
  }
  const report = judgeToken(results);
  tokenCache = { at: Date.now(), report };
  return report;
}
