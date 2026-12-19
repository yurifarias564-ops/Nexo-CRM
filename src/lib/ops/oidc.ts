import { createPublicKey, verify as verifySig, type webcrypto } from "node:crypto";

type JsonWebKey = webcrypto.JsonWebKey;

// Verificação do token OIDC que o GitHub Actions emite para os jobs com `id-token: write`.
// É assim que a Central sabe que o retorno veio do job confiável do nosso workflow, na main,
// disparado por repository_dispatch — e não da IA, que não tem como pedir esse token.

export const OIDC_ISSUER = "https://token.actions.githubusercontent.com";
export const OIDC_AUDIENCE = "nexo-ops";

export interface OidcClaims {
  iss: string; aud: string | string[]; exp: number; nbf?: number; iat?: number; jti?: string;
  repository: string; ref: string; event_name: string; workflow_ref: string; run_id: string; run_attempt?: string; sha?: string;
}

type Jwks = { keys: (JsonWebKey & { kid?: string })[] };
let cache: { at: number; jwks: Jwks } | null = null;

export async function githubJwks(): Promise<Jwks> {
  if (cache && Date.now() - cache.at < 3600_000) return cache.jwks;
  const res = await fetch(`${OIDC_ISSUER}/.well-known/jwks`, { signal: AbortSignal.timeout(10_000) });
  if (!res.ok) throw new Error(`JWKS do GitHub indisponível (${res.status})`);
  cache = { at: Date.now(), jwks: (await res.json()) as Jwks };
  return cache.jwks;
}

const b64url = (s: string) => Buffer.from(s.replace(/-/g, "+").replace(/_/g, "/"), "base64");

export class OidcError extends Error {}

/**
 * Confere assinatura (RS256 com a chave pública do GitHub), emissor, público, validade e
 * de onde veio: repositório, branch main, evento (workflow_dispatch) e o arquivo de workflow esperado.
 */
export async function verifyGithubOidc(
  jwt: string,
  expect: { repository: string; workflowFile: string; event?: string },
  jwks: () => Promise<Jwks> = githubJwks,
  now = Date.now(),
): Promise<OidcClaims> {
  const parts = jwt.split(".");
  if (parts.length !== 3) throw new OidcError("token malformado");
  const [h, p, s] = parts as [string, string, string];
  let header: { alg?: string; kid?: string }, claims: OidcClaims;
  try {
    header = JSON.parse(b64url(h).toString("utf8"));
    claims = JSON.parse(b64url(p).toString("utf8"));
  } catch { throw new OidcError("token ilegível"); }
  if (header.alg !== "RS256" || !header.kid) throw new OidcError("algoritmo não aceito");
  const jwk = (await jwks()).keys.find((k) => k.kid === header.kid);
  if (!jwk) throw new OidcError("chave desconhecida");
  const ok = verifySig("RSA-SHA256", Buffer.from(`${h}.${p}`), createPublicKey({ key: jwk, format: "jwk" }), b64url(s));
  if (!ok) throw new OidcError("assinatura inválida");

  const t = Math.floor(now / 1000);
  if (claims.iss !== OIDC_ISSUER) throw new OidcError("emissor inválido");
  const aud = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
  if (!aud.includes(OIDC_AUDIENCE)) throw new OidcError("público inválido");
  if (!claims.exp || claims.exp < t) throw new OidcError("token vencido");
  if ((claims.nbf ?? 0) > t + 60 || (claims.iat ?? 0) > t + 60) throw new OidcError("token do futuro");
  const repo = expect.repository.toLowerCase();
  if ((claims.repository ?? "").toLowerCase() !== repo) throw new OidcError("repositório inválido");
  if (claims.ref !== "refs/heads/main") throw new OidcError("só a main é aceita");
  if (claims.event_name !== (expect.event ?? "workflow_dispatch")) throw new OidcError("evento inválido");
  if ((claims.workflow_ref ?? "").toLowerCase() !== `${repo}/.github/workflows/${expect.workflowFile}@refs/heads/main`) throw new OidcError("workflow inválido");
  if (!/^\d+$/.test(claims.run_id ?? "")) throw new OidcError("execução inválida");
  return claims;
}
