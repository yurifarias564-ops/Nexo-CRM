import { logError } from "@/lib/ops/errors";
import { isCronRequest } from "@/lib/cron";
import { watchAll } from "@/lib/whatsapp/watchdog";
import { refreshAvatars } from "@/lib/whatsapp/avatars";
import { dispatchEvents, syncStale } from "@/lib/meta-ads";
import { expireSupportAccess, runPartnerBilling } from "@/lib/platform/partners";
import { processAutomations } from "@/lib/automations/engine";
import { sendCreditDigests } from "@/lib/credit";

export const runtime = "nodejs";
export const maxDuration = 120;
export const dynamic = "force-dynamic";

/** Vigia da conexão por QR Code. Chamado a cada minuto pelo pg_cron do Supabase. */
async function handle(req: Request) {
  if (!isCronRequest(req)) return new Response("unauthorized", { status: 401 });
  try {
    const watch = await watchAll(40_000).catch((e) => { logError("vigia", e); return null; });
    const avatars = await refreshAvatars(8).catch(() => 0);
    // Meta Ads: eventos de venda/lead para o pixel e números dos anúncios (a cada hora por conta)
    const metaEvents = await dispatchEvents(40).catch((e) => { logError("meta eventos", e); return 0; });
    const metaSync = new Date().getMinutes() % 10 === 0 ? await syncStale(2).catch(() => 0) : 0;
    // Cobrança dos parceiros nos grupos (no dia do vencimento e 2 dias depois, se não pagou)
    const partnerBills = new Date().getMinutes() % 15 === 5 ? await runPartnerBilling().catch((e) => { logError("parceiros", e); return 0; }) : 0;
    if (new Date().getMinutes() % 15 === 6) await expireSupportAccess().catch((e) => logError("suporte", e));
    if (new Date().getMinutes() === 9) {
      const { refreshInstagramTokens } = await import("@/lib/instagram-ingest");
      await refreshInstagramTokens().catch((e) => logError("instagram", e));
    }
    if (new Date().getMinutes() % 15 === 7) {
      const { runPaymentAccountsTick } = await import("@/lib/payments/asaas-store");
      await runPaymentAccountsTick().catch((e) => logError("pix nexo", e));
    }
    // Resumo da manhã das análises de crédito (na hora escolhida por cada loja)
    if (new Date().getMinutes() % 10 === 1) await sendCreditDigests().catch((e) => logError("crédito resumo", e));
    // Automações: acontecimentos novos, esperas que terminaram e (a cada 10 min) leads parados
    const automations = await processAutomations({ idle: new Date().getMinutes() % 10 === 3 }).catch((e) => { logError("automações", e); return null; });
    return Response.json({ watch, avatars, metaEvents, metaSync, partnerBills, automations });
  } catch (e) {
    logError("cron whatsapp-watch", e);
    return new Response("error", { status: 500 });
  }
}

export const GET = handle;
export const POST = handle;
