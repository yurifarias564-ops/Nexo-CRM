"use client";
import { useState } from "react";
import { BookOpenCheck } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { relativeTime } from "@/lib/utils";
import { SITUATIONS, type Situation } from "@/lib/ai/reader-shared";

/** Última leitura da IA na ficha do lead + botão para ler agora. */
export function AiReaderCard({ leadId, situation, reason, at, onDone }: { leadId: string; situation: string | null | undefined; reason: string | null | undefined; at: string | null | undefined; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const label = situation && situation in SITUATIONS ? SITUATIONS[situation as Situation].label : situation === "nenhuma" ? "Sem situação definida ainda" : null;

  async function run() {
    setBusy(true);
    try {
      const res = await fetch("/api/ai/reader/run", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ leadId }) });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error);
      const parts = [data.moved ? `movido para ${data.moved}` : null, data.tags?.length ? `tags: ${data.tags.join(", ")}` : null].filter(Boolean);
      toast.success(parts.length ? `IA leu a conversa: ${parts.join(" · ")}` : "IA leu a conversa: nada para mudar");
      onDone();
    } catch (e) { toast.error((e as Error).message); } finally { setBusy(false); }
  }

  return (
    <div className="rounded-lg border border-line bg-ink-850 p-3">
      <div className="flex items-center justify-between gap-2">
        <span className="label mb-0 flex items-center gap-1.5"><BookOpenCheck className="h-3.5 w-3.5 text-brand-300" /> Leitura da IA</span>
        <Button size="sm" variant="outline" onClick={() => void run()} loading={busy}>Ler conversa agora</Button>
      </div>
      {label ? (
        <div className="mt-2 text-sm">
          <p className="font-medium text-slate-100">{label}{at ? <span className="ml-2 text-xs font-normal text-slate-500">{relativeTime(at)}</span> : null}</p>
          {reason && <p className="mt-0.5 text-slate-400">{reason}</p>}
        </div>
      ) : <p className="mt-2 text-sm text-slate-600">A IA ainda não leu as conversas deste lead.</p>}
    </div>
  );
}
