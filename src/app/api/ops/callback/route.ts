import { fail, HttpError, ok, readJson } from "@/lib/http";
import { CallbackBody, handleCallback } from "@/lib/ops/investigate";
import { githubRepo } from "@/lib/ops/github";
import { OidcError, verifyGithubOidc } from "@/lib/ops/oidc";
import { rateLimit } from "@/lib/rate-limit";

export const runtime = "nodejs";
export const maxDuration = 60;

/**
 * Retorno do GitHub Actions. Autenticação: token OIDC assinado pelo GitHub, emitido só nos jobs
 * confiáveis (inicio/publicar/rollback), do nosso repositório, na main, por repository_dispatch.
 */
export async function POST(req: Request) {
  try {
    await rateLimit(`ops-callback:${req.headers.get("x-forwarded-for")?.split(",")[0] ?? "?"}`, 60, 60);
    const auth = req.headers.get("authorization") ?? "";
    if (!auth.startsWith("Bearer ")) throw new HttpError(401, "sem autenticação");
    const body = CallbackBody.parse(await readJson(req, 300_000));
    const workflowFile = body.phase === "rolled_back" || body.phase === "rollback_failed" ? "ops-rollback.yml" : "ops-autofix.yml";
    let claims;
    try {
      claims = await verifyGithubOidc(auth.slice(7), { repository: githubRepo(), workflowFile });
    } catch (e) {
      if (e instanceof OidcError) throw new HttpError(401, `retorno recusado: ${e.message}`);
      throw e;
    }
    return ok(await handleCallback(body, claims.run_id));
  } catch (e) {
    return fail(e);
  }
}
