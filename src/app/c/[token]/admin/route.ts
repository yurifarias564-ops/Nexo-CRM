import { NextResponse } from "next/server";
import { supabaseAdmin } from "@/lib/supabase/admin";
import { supabaseServer } from "@/lib/supabase/server";
import { orgByToken } from "@/lib/team-server/share";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/**
 * "Área do administrador" do link do checklist: pede o login do CRM e abre o
 * Painel do gestor da empresa deste link. Só entra quem é dono ou administrador
 * dela; o vendedor que só tem o link continua vendo apenas o checklist.
 */
export async function GET(req: Request, { params }: { params: Promise<{ token: string }> }) {
  const { token } = await params;
  const here = `/c/${token}`;
  const to = (path: string) => NextResponse.redirect(new URL(path, req.url));
  let orgId: string;
  try { ({ orgId } = await orgByToken(token)); } catch { return to(here); }

  const sb = await supabaseServer();
  const { data } = await sb.auth.getClaims();
  const userId = data?.claims?.sub as string | undefined;
  if (!userId) return to(`/login?next=${encodeURIComponent(`${here}/admin`)}`);

  const db = supabaseAdmin();
  const { data: member } = await db.from("organization_members").select("role").eq("organization_id", orgId).eq("user_id", userId).maybeSingle();
  if (!member || !["owner", "admin"].includes(String(member.role))) return to(`${here}?admin=negado`);

  await db.from("profiles").update({ current_organization_id: orgId }).eq("id", userId);
  return to("/time?aba=painel");
}
