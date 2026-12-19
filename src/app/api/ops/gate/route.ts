import { fail, HttpError, ok, readJson } from "@/lib/http";
import { GATE_WORKFLOW, GateBody, gate } from "@/lib/ops/investigate";
import { githubRepo } from "@/lib/ops/github";
import { OidcError, verifyGithubOidc } from "@/lib/ops/oidc";
import { rateLimit } from "@/lib/rate-limit";

export const runtime = "nodejs";
export const maxDuration = 30;

/**
 * Portão dos workflows. O GitHub só recebe da Central um ID; o workflow pergunta aqui o que fazer.
 * Autenticação: token OIDC do GitHub (nosso repositório, main, workflow_dispatch, workflow certo
 * para o tipo de pedido). Cada liberação é consumida uma única vez e amarrada ao run_id.
 */
export async function POST(req: Request) {
  try {
    await rateLimit(`ops-gate:${req.headers.get("x-forwarded-for")?.split(",")[0] ?? "?"}`, 30, 60);
    const auth = req.headers.get("authorization") ?? "";
    if (!auth.startsWith("Bearer ")) throw new HttpError(401, "sem autenticação");
    const body = GateBody.parse(await readJson(req, 2_000));
    let claims;
    try {
      claims = await verifyGithubOidc(auth.slice(7), { repository: githubRepo(), workflowFile: GATE_WORKFLOW[body.kind] });
    } catch (e) {
      if (e instanceof OidcError) throw new HttpError(401, `pedido recusado: ${e.message}`);
      throw e;
    }
    return ok(await gate(body, claims.run_id));
  } catch (e) {
    return fail(e);
  }
}
