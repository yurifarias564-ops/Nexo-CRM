"use client";
import { useCallback, useEffect, useState } from "react";
import { Clock, MessageCircle, Send } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/misc";
import { cn } from "@/lib/utils";

interface Row { row: number; grupo: string; ativo: boolean; hora: string; prox: string; previa: string; ultimo: string; status: string; ok: boolean; erro: string; textos: string[] }
interface Report { agora: string; hoje: string; ativo: boolean; horario: string; prox: string; previa: string; rows: Row[] }

/** Painel do gestor → relatório diário no grupo do WhatsApp (horário, liga/desliga, prévia). */
export function ReportCard() {
  const [rep, setRep] = useState<Report | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [hora, setHora] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [ver, setVer] = useState(false);

  const apply = useCallback((r: Report) => { setRep(r); setErr(null); setHora((h) => h || r.horario || ""); }, []);
  const load = useCallback(async () => {
    const res = await fetch("/api/team/report", { cache: "no-store" });
    const j = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(j.error ?? "Não foi possível ler o relatório");
    return j.report as Report;
  }, []);
  useEffect(() => {
    let alive = true;
    load().then((r) => { if (alive) apply(r); }, (e: Error) => { if (alive) setErr(e.message); });
    return () => { alive = false; };
  }, [load, apply]);

  async function act(action: "horario" | "auto" | "previa", extra: Record<string, unknown> = {}) {
    setBusy(action);
    try {
      const res = await fetch("/api/team/report", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ action, ...extra }) });
      const j = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(j.error ?? "Não deu certo");
      apply(j.report as Report);
      toast.success(action === "horario" ? "Horário salvo" : action === "auto" ? "Envio automático atualizado" : "Prévia enviada no seu grupo");
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  const rows = rep?.rows ?? [];
  const first = rows.find((r) => r.ativo) ?? rows[0];
  return (
    <div className="card overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-5 py-3.5">
        <h3 className="flex items-center gap-2 font-semibold text-white"><MessageCircle className="h-4 w-4 text-emerald-300" /> Relatório do dia no WhatsApp</h3>
        {rep && <span className={cn("rounded-full px-2.5 py-0.5 text-xs font-medium", rep.ativo ? "bg-emerald-500/15 text-emerald-300" : "bg-ink-700 text-slate-400")}>{rep.ativo ? "Envio automático ligado" : "Envio automático desligado"}</span>}
      </div>
      <div className="space-y-4 px-5 py-4 text-sm">
        {err ? <p className="text-amber-300">{err}</p> : !rep ? <div className="flex h-16 items-center justify-center"><Spinner /></div> : (
          <>
            {first && (
              <p className="text-slate-400">
                {first.ativo && first.prox ? <>Próximo envio: <b className="text-slate-200">{first.prox}</b>{first.previa && <> · prévia no seu grupo: <b className="text-slate-200">{first.previa}</b></>}</> : "Sem envio agendado."}
                {first.grupo && <> · grupo: <b className="text-slate-200">{first.grupo}</b></>}
                {first.ultimo && <> · último: {first.ultimo} {first.status}</>}
              </p>
            )}
            <div className="flex flex-wrap items-end gap-2">
              <label className="flex flex-col gap-1">
                <span className="text-xs font-medium text-slate-400">Horário do envio automático</span>
                <input type="time" value={hora} onChange={(e) => setHora(e.target.value)} className="h-10 rounded-lg border border-line bg-ink-900 px-3 text-slate-100" />
              </label>
              <Button onClick={() => act("horario", { hora })} disabled={!hora || !!busy}><Clock className="h-4 w-4" /> {busy === "horario" ? "Salvando…" : "Salvar horário"}</Button>
              <Button variant="secondary" onClick={() => act("auto", { ligado: !rep.ativo })} disabled={!!busy}>{busy === "auto" ? "…" : rep.ativo ? "Desligar automático" : "Ligar automático"}</Button>
              <Button variant="secondary" onClick={() => act("previa")} disabled={!!busy}><Send className="h-4 w-4" /> {busy === "previa" ? "Enviando…" : "Prévia no meu grupo"}</Button>
            </div>
            <p className="text-xs text-slate-500">A prévia chega no seu grupo 60 min antes; no horário vai direto para o grupo do cliente (segunda a sexta).</p>
            {first && (first.ok ? (
              <div>
                <button onClick={() => setVer((v) => !v)} className="text-xs font-medium text-brand-300 hover:underline">{ver ? "Esconder texto" : "Ver como vai sair agora"}</button>
                {ver && <div className="mt-2 space-y-2">{first.textos.map((t, i) => <pre key={i} className="whitespace-pre-wrap rounded-lg border border-line bg-ink-900 p-3 font-sans text-[13px] text-slate-200">{t}</pre>)}</div>}
              </div>
            ) : <p className="text-xs text-amber-300">{first.erro}</p>)}
          </>
        )}
      </div>
    </div>
  );
}
