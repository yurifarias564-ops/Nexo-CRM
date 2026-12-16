import { fail, ok, readJson } from "@/lib/http";
import { CallbackBody, handleCallback } from "@/lib/ops/investigate";
import { rateLimit } from "@/lib/rate-limit";

export const runtime = "nodejs";
export const maxDuration = 60;

/** Retorno do GitHub Actions (token de uso único por investigação). */
export async function POST(req: Request) {
  try {
    await rateLimit(`ops-callback:${req.headers.get("x-forwarded-for")?.split(",")[0] ?? "?"}`, 60, 60);
    const body = CallbackBody.parse(await readJson(req, 300_000));
    return ok(await handleCallback(body));
  } catch (e) {
    return fail(e);
  }
}
