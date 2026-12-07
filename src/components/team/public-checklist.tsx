"use client";
/* eslint-disable @next/next/no-img-element -- logo da empresa (personalização) */
import { useCallback, useMemo, useState } from "react";
import { useSearchParams } from "next/navigation";
import { ClipboardCheck, LockKeyhole } from "lucide-react";
import { Spinner } from "@/components/ui/misc";
import { Checklist } from "./checklist";
import { normalizeBase, publicTeamApi, TeamApiContext, useTeamBase, type TeamBase } from "./data";

/** Página do link do cliente: só o checklist do time daquela empresa, sem login. */
export function PublicChecklist({ token }: { token: string }) {
  const api = useMemo(() => publicTeamApi(token), [token]);
  const [org, setOrg] = useState<{ name: string; logo: string | null; color: string | null }>({ name: "", logo: null, color: null });
  const load = useCallback(async (): Promise<TeamBase> => {
    const r = await fetch(`/api/checklist/${encodeURIComponent(token)}?scope=base`, { cache: "no-store" });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error ?? "Link inválido");
    setOrg({ name: j.orgName ?? "", logo: j.brand?.logo ?? null, color: j.brand?.color ?? null });
    return normalizeBase(j);
  }, [token]);
  const { base, error, reload } = useTeamBase(load);
  const denied = useSearchParams().get("admin") === "negado";
  const empty = !!base && (!base.sellers.some((s) => s.active) || !base.metrics.some((m) => m.active));

  return (
    <div className="min-h-dvh bg-ink-950">
      <div className="mx-auto max-w-5xl space-y-6 p-4 md:p-8">
        <div className="flex items-center gap-4 border-b border-line pb-5">
          {org.logo
            ? <img src={org.logo} alt="" className="h-14 w-14 shrink-0 rounded-xl bg-white/5 object-contain p-1" />
            : <span className="flex h-14 w-14 shrink-0 items-center justify-center rounded-xl text-2xl font-bold text-white" style={{ background: org.color ?? "rgb(var(--brand-500))" }}>{org.name.trim()[0]?.toUpperCase() ?? <ClipboardCheck className="h-6 w-6" />}</span>}
          <div className="min-w-0">
            <p className="font-mono text-[11px] uppercase tracking-[0.2em] text-slate-500">Checklist do dia</p>
            <h1 className="truncate text-2xl font-bold uppercase tracking-tight text-white sm:text-3xl">{org.name || " "}</h1>
          </div>
        </div>
        {error ? <div className="card px-6 py-12 text-center text-sm text-red-300">{error}</div>
          : !base ? <div className="card flex h-48 items-center justify-center"><Spinner /></div>
            : empty ? <div className="card px-6 py-12 text-center text-sm text-slate-400">O checklist desta empresa ainda está sendo configurado.</div>
              : <TeamApiContext.Provider value={api}><Checklist base={base} reloadBase={reload} /></TeamApiContext.Provider>}
        {denied && <p className="text-center text-sm text-amber-300">Este login não é administrador desta empresa. Entre com a conta do dono ou de um administrador.</p>}
        <div className="flex justify-center border-t border-line pt-5">
          <a href={`/c/${encodeURIComponent(token)}/admin`} className="inline-flex items-center gap-2 rounded-lg border border-line px-4 py-2 text-sm font-medium text-slate-300 transition hover:bg-ink-800 hover:text-white">
            <LockKeyhole className="h-4 w-4" /> Área do administrador
          </a>
        </div>
      </div>
    </div>
  );
}
