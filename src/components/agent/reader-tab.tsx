"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import { BookOpenCheck, GitBranch, Tag as TagIcon, Timer } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Field, Spinner } from "@/components/ui/misc";
import { useWorkspace } from "@/components/workspace";
import { cn } from "@/lib/utils";
import { guessStages, readerWithDefaults, SITUATION_IDS, SITUATIONS, type ReaderSettings, type Situation } from "@/lib/ai/reader-shared";

type Provider = ReaderSettings["provider"];
const PROVIDER_LABEL: Record<Provider, string> = { gemini: "Gemini (gratuito com limite)", groq: "Groq (gratuito com limite)", claude: "Claude (pago por uso)" };

function Section({ icon: I, title, hint, children }: { icon: typeof Timer; title: string; hint?: string; children: React.ReactNode }) {
  return (
    <section className="space-y-3 rounded-xl border border-line bg-ink-900 p-4">
      <div>
        <h3 className="flex items-center gap-2 font-semibold text-white"><I className="h-4 w-4 text-brand-300" /> {title}</h3>
        {hint && <p className="mt-0.5 text-xs text-slate-500">{hint}</p>}
      </div>
      {children}
    </section>
  );
}

export function ReaderTab() {
  const ws = useWorkspace();
  const [s, setS] = useState<ReaderSettings | null>(null);
  const [saved, setSaved] = useState("");
  const [keys, setKeys] = useState<Record<Provider, boolean>>({ gemini: false, groq: false, claude: false });
  const [models, setModels] = useState<Record<Provider, { id: string; label: string }[]>>({ gemini: [], groq: [], claude: [] });
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    const res = await fetch("/api/ai/reader");
    const data = await res.json();
    if (!res.ok) { toast.error(data.error); return; }
    let st = readerWithDefaults(data.settings);
    setSaved(JSON.stringify(st));
    // Primeira vez: sugere as etapas pelo nome
    if (!st.enabled && SITUATION_IDS.every((k) => !st.rules.situations[k].stage_id)) {
      const g = guessStages(ws.stages.filter((x) => x.pipeline_id === ws.pipelines[0]?.id));
      st = { ...st, rules: { ...st.rules, situations: Object.fromEntries(SITUATION_IDS.map((k) => [k, { ...st.rules.situations[k], stage_id: g[k] }])) as ReaderSettings["rules"]["situations"] } };
    }
    setS(st); setKeys(data.keys); setModels(data.models);
  }, [ws.stages, ws.pipelines]);
  useEffect(() => { const t = setTimeout(() => void load(), 0); return () => clearTimeout(t); }, [load]);

  const dirty = useMemo(() => Boolean(s) && JSON.stringify(s) !== saved, [s, saved]);
  if (!s) return <div className="flex justify-center py-10"><Spinner /></div>;
  const set = (p: Partial<ReaderSettings>) => setS({ ...s, ...p });
  const setRules = (p: Partial<ReaderSettings["rules"]>) => set({ rules: { ...s.rules, ...p } });
  const setSit = (k: Situation, p: Partial<ReaderSettings["rules"]["situations"][Situation]>) =>
    setRules({ situations: { ...s.rules.situations, [k]: { ...s.rules.situations[k], ...p } } });

  async function save() {
    setBusy(true);
    try {
      const res = await fetch("/api/ai/reader", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(s) });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error);
      const st = readerWithDefaults(data.settings);
      setS(st); setSaved(JSON.stringify(st));
      toast.success(st.enabled ? "Leitura automática ligada" : "Leitura automática salva");
    } catch (e) { toast.error((e as Error).message); } finally { setBusy(false); }
  }

  const pipelines = ws.pipelines;
  return (
    <div className="space-y-5">
      <div className="rounded-xl border border-brand-500/30 bg-brand-500/5 p-4 text-sm text-slate-300">
        <p className="font-semibold text-white">Como funciona</p>
        <p className="mt-1">A IA <b>lê todas as conversas de cada lead</b> — do vendedor, do agente e do cliente. Lead que chega do <b>anúncio</b> ganha a tag na hora.
          Quando falam em <b>indicação</b>, a IA confere na hora e marca. Depois de <b>{s.idle_minutes} minutos sem mensagem nova</b>, ela lê a conversa inteira,
          coloca a tag da situação e <b>move o lead para a etapa certa</b>. O motivo aparece na ficha do lead.</p>
        <p className="mt-2 text-xs text-slate-400">Segurança: venda feita nunca volta; perdido só volta se o cliente escrever de novo; entre etapas abertas o lead só anda para frente. Funciona com o agente de IA ligado ou desligado.</p>
      </div>

      <Section icon={BookOpenCheck} title="Leitura automática de conversas">
        <label className="flex items-center gap-3 text-sm text-slate-200">
          <input type="checkbox" checked={s.enabled} onChange={(e) => set({ enabled: e.target.checked })} />
          Ligar: a IA lê as conversas, coloca tags e move os leads no funil
        </label>
        <div className="grid gap-3 sm:grid-cols-3">
          <Field label="IA que faz a leitura">
            <select className="field" value={s.provider} onChange={(e) => set({ provider: e.target.value as Provider, model: null })}>
              {(Object.keys(PROVIDER_LABEL) as Provider[]).map((p) => <option key={p} value={p}>{PROVIDER_LABEL[p]}{keys[p] ? "" : " — sem chave"}</option>)}
            </select>
          </Field>
          <Field label="Modelo">
            <select className="field" value={s.model ?? ""} onChange={(e) => set({ model: e.target.value || null })}>
              <option value="">Padrão</option>
              {models[s.provider]?.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
            </select>
          </Field>
          <Field label="Agir depois de (min sem mensagem)">
            <input className="field" type="number" min={5} max={1440} value={s.idle_minutes} onChange={(e) => set({ idle_minutes: Math.max(5, Math.min(1440, Number(e.target.value) || 30)) })} />
          </Field>
        </div>
        {!keys[s.provider] && <p className="text-xs text-amber-300">Cadastre a chave desta IA na aba Configuração (a mesma do agente serve).</p>}
      </Section>

      <Section icon={TagIcon} title="Origem do lead" hint="Deixe em branco para não marcar.">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Tag para quem veio do anúncio (na hora que chega)">
            <input className="field" maxLength={40} value={s.rules.ad_tag} onChange={(e) => setRules({ ad_tag: e.target.value })} />
          </Field>
          <Field label="Tag para quem veio por indicação (a IA confirma na conversa)">
            <input className="field" maxLength={40} value={s.rules.referral_tag} onChange={(e) => setRules({ referral_tag: e.target.value })} />
          </Field>
        </div>
      </Section>

      <Section icon={GitBranch} title="Situação → tag e etapa" hint="Para cada situação que a IA identificar: qual tag colocar e para qual etapa mover. “Não mover” só coloca a tag.">
        <div className="space-y-2">
          {SITUATION_IDS.map((k) => (
            <div key={k} className="grid items-end gap-2 rounded-lg border border-line bg-ink-800 p-3 sm:grid-cols-[1.2fr_1fr_1fr]">
              <div>
                <p className="text-sm font-medium text-white">{SITUATIONS[k].label}</p>
                <p className="text-xs text-slate-500">{SITUATIONS[k].hint}</p>
              </div>
              <Field label="Tag">
                <input className="field" maxLength={40} value={s.rules.situations[k].tag} onChange={(e) => setSit(k, { tag: e.target.value })} />
              </Field>
              <Field label="Mover para">
                <select className={cn("field", !s.rules.situations[k].stage_id && "text-slate-400")} value={s.rules.situations[k].stage_id ?? ""} onChange={(e) => setSit(k, { stage_id: e.target.value || null })}>
                  <option value="">Não mover</option>
                  {pipelines.map((p) => (
                    <optgroup key={p.id} label={p.name}>
                      {ws.stages.filter((x) => x.pipeline_id === p.id).map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
                    </optgroup>
                  ))}
                </select>
              </Field>
            </div>
          ))}
        </div>
        <p className="text-xs text-slate-500">Se a loja tiver mais de um funil, a IA usa a etapa com o mesmo nome no funil do lead.</p>
      </Section>

      <Section icon={Timer} title="Ajustes finos">
        <Field label={`Confiança mínima para agir: ${s.rules.min_confidence}%`} hint="Mais alto = a IA só mexe quando está bem segura.">
          <input type="range" min={50} max={95} step={5} value={s.rules.min_confidence} onChange={(e) => setRules({ min_confidence: Number(e.target.value) })} className="w-full" />
        </Field>
        <Field label="Instruções da loja para a leitura (opcional)" hint='Ex.: "Venda só conta quando o vendedor escrever VENDIDO." ou "Proposta enviada já é negociação."'>
          <textarea className="field min-h-24" maxLength={3000} value={s.rules.notes} onChange={(e) => setRules({ notes: e.target.value })} />
        </Field>
      </Section>

      {dirty && (
        <div className="sticky bottom-3 z-10 flex items-center justify-end gap-2 rounded-xl border border-brand-400/30 bg-ink-850/95 p-3 shadow-xl backdrop-blur">
          <span className="mr-auto text-sm text-slate-300">Alterações não salvas.</span>
          <Button onClick={() => void save()} loading={busy}>Salvar</Button>
        </div>
      )}
    </div>
  );
}
