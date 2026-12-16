"use client";
import { useCallback, useEffect, useState } from "react";
import { Activity, BookOpen, CheckCircle2, ExternalLink, FlaskConical, GitPullRequest, History, Radar, RotateCcw, Settings2, ShieldAlert, ShieldCheck, XCircle } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Field, Modal, Spinner } from "@/components/ui/misc";
import { cn, relativeTime } from "@/lib/utils";

type Row = Record<string, unknown>;
interface Incident { id: string; title: string; component: string; severity: string; level: number; status: string; message: string | null; occurrences: number; reopened: number; first_seen: string; last_seen: string; synthetic: boolean; fingerprint: string }
interface Investigation { id: string; incident_id: string; mode: string; status: string; created_at: string; finished_at: string | null; root_cause: string | null; plan?: string | null; level: number | null; level_reason: string | null; pr_url: string | null; tests_ok: boolean | null; tests_output?: string | null; decision: string | null; run_url: string | null; tokens_in: number | null; tokens_out: number | null; cost_usd: number | null; files: string[]; merged_sha: string | null; tested_sha?: string | null; invalid_reason?: string | null; rejected?: string | null; ensaio?: boolean; revert_pr_url?: string | null; publish_status?: string | null; publish_error?: string | null; publish_stale?: boolean; rollback_status?: string | null; rollback_requested_at?: string | null }
interface Solution { id: string; fingerprint: string; component: string; error_message: string | null; root_cause: string | null; fix_summary: string | null; files: string[]; status: string; tests_ok: boolean | null; prevention: string | null; recurrence_risk: string | null; monitor_rule: string | null; pr_url: string | null; created_at: string; code_version: string | null }
interface Settings { enabled: boolean; alert_phone: string | null; alert_channel_id: string | null; auto_publish_level1: boolean; auto_publish_after: string; max_investigations_per_day: number; rehearsal_until?: string | null }
interface Overview {
  settings: Settings | null; configError?: string | null;
  github: { configured: boolean; repo: string };
  channels: { id: string; name: string; provider: string; status: string }[];
  lastCheckAt: string | null; nextAuditAt: string | null;
  checks: { check_key: string; component: string; status: string; detail: string | null; ran_at: string }[];
  incidents: Incident[]; investigations: Investigation[]; audits: { id: string; started_at: string; finished_at: string | null; status: string; step: number; report: Row }[];
  solutions: Solution[]; actions: { id: number; at: string; action: string; details: Row }[];
  cost: { investigacoes_30d: number; tokens_in_30d: number; tokens_out_30d: number; custo_usd_30d: number };
}

const SEV: Record<string, string> = { baixa: "bg-sky-500/15 text-sky-300", media: "bg-amber-500/15 text-amber-300", alta: "bg-orange-500/15 text-orange-300", critica: "bg-red-500/20 text-red-300" };
const STATUS: Record<string, string> = { aberto: "Aberto", investigando: "Investigando", aguardando_aprovacao: "Aguardando aprovação", corrigido: "Corrigido (observando)", resolvido: "Resolvido", ignorado: "Ignorado" };
const ACTIVE = ["aberto", "investigando", "aguardando_aprovacao", "corrigido"];
const PUBLISH: Record<string, string> = { pendente: "pedida, aguardando o GitHub", em_andamento: "o GitHub está conferindo e publicando", publicada: "publicada", falhou: "não publicada (dá para pedir de novo)", fechar: "PR será fechado", fechando: "fechando o PR", fechada: "PR fechado" };
const ROLLBACK: Record<string, string> = { aguardando_confirmacao: "aguardando sua confirmação", confirmado: "confirmada, aguardando o GitHub", em_andamento: "o GitHub está revertendo (PR + CI)", concluido: "concluída", falhou: "falhou — nada foi publicado", cancelado: "cancelada" };
const TABS = [
  { id: "geral", label: "Visão geral", icon: Radar },
  { id: "incidentes", label: "Ocorrências", icon: ShieldAlert },
  { id: "correcoes", label: "Investigações e correções", icon: GitPullRequest },
  { id: "memoria", label: "Memória técnica", icon: BookOpen },
  { id: "varreduras", label: "Varreduras", icon: History },
  { id: "config", label: "Configuração", icon: Settings2 },
] as const;

const Pill = ({ className, children }: { className?: string; children: React.ReactNode }) => <span className={cn("rounded-full px-2 py-0.5 text-[11px] font-medium", className)}>{children}</span>;
const when = (s: string | null | undefined) => (s ? new Date(s).toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short" }) : "—");

async function api<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, { ...init, headers: { "content-type": "application/json", ...(init?.headers ?? {}) } });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error ?? `Erro ${res.status}`);
  return data as T;
}

function Card({ title, value, tone, hint }: { title: string; value: React.ReactNode; tone?: "ok" | "warn" | "bad"; hint?: string }) {
  return (
    <div className="rounded-xl border border-line bg-ink-900 p-4">
      <p className="text-xs text-slate-500">{title}</p>
      <p className={cn("mt-1 text-2xl font-semibold", tone === "bad" ? "text-red-300" : tone === "warn" ? "text-amber-300" : "text-white")}>{value}</p>
      {hint && <p className="mt-0.5 text-xs text-slate-500">{hint}</p>}
    </div>
  );
}

export function OpsCenter() {
  const [d, setD] = useState<(Overview & { loadedAt: number }) | null>(null);
  const [tab, setTab] = useState<(typeof TABS)[number]["id"]>("geral");
  const [open, setOpen] = useState<string | null>(null);

  const load = useCallback(async () => {
    try { setD({ ...(await api<Overview>("/api/ops/overview")), loadedAt: Date.now() }); } catch (e) { toast.error((e as Error).message); }
  }, []);
  useEffect(() => {
    const t = setTimeout(() => void load(), 0);
    const i = setInterval(() => void load(), 60_000);
    return () => { clearTimeout(t); clearInterval(i); };
  }, [load]);

  if (!d) return <div className="flex justify-center py-16"><Spinner /></div>;
  if (!d.settings) return (
    // Configuração ilegível: nada de valores padrão na tela. A ocorrência e o alerta de emergência saem pelo monitor.
    <div className="space-y-3 rounded-xl border border-red-500/40 bg-red-500/10 p-5 text-sm">
      <p className="flex items-center gap-2 font-semibold text-red-200"><ShieldAlert className="h-5 w-5" /> A configuração da Central não pôde ser carregada</p>
      <p className="text-red-200/90">{d.configError ?? "erro desconhecido"}</p>
      <p className="text-slate-300">Enquanto isso: alertas normais e investigações ficam parados (não há para onde mandar com segurança). O monitor registra a ocorrência crítica e usa a rota de emergência, se ela estiver configurada. Se a mensagem fala de coluna ausente, falta aplicar a migração da Central.</p>
      <Button size="sm" variant="outline" onClick={() => void load()}>Tentar de novo</Button>
    </div>
  );
  const settings = d.settings;
  const active = d.incidents.filter((i) => ACTIVE.includes(i.status));
  const critical = active.filter((i) => i.severity === "critica");
  const awaiting = active.filter((i) => i.status === "aguardando_aprovacao");
  const fixed = d.investigations.filter((i) => i.decision === "aprovada").length;
  const fails = d.checks.filter((c) => c.status === "fail").length;
  const warns = d.checks.filter((c) => c.status === "warn").length;
  const stale = !d.lastCheckAt || d.loadedAt - new Date(d.lastCheckAt).getTime() > 15 * 60_000;
  const health = !settings.enabled ? "Desligada" : stale ? "Monitor parado" : critical.length || fails ? "Com falhas" : warns || active.length ? "Atenção" : "Saudável";
  const tone = health === "Saudável" ? "ok" : health === "Atenção" ? "warn" : "bad";

  return (
    <div className="mx-auto max-w-6xl space-y-5 p-4 md:p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold text-white"><ShieldCheck className="h-5 w-5 text-brand-300" /> Central de Autonomia</h1>
          <p className="text-sm text-slate-400">Monitoramento 24 h, varredura a cada 5 horas, investigação e correção com aprovação.</p>
        </div>
        <Button variant="outline" size="sm" onClick={() => void load()}>Atualizar</Button>
      </div>

      <div className="flex gap-1 overflow-x-auto rounded-lg border border-line bg-ink-900 p-1 text-sm" role="tablist">
        {TABS.map(({ id, label, icon: I }) => (
          <button key={id} role="tab" aria-selected={tab === id} onClick={() => setTab(id)}
            className={cn("flex shrink-0 items-center gap-1.5 rounded-md px-3 py-1.5 font-medium transition", tab === id ? "bg-ink-700 text-white" : "text-slate-400 hover:text-slate-200")}>
            <I className="h-4 w-4" /> {label}
            {id === "incidentes" && active.length > 0 && <Pill className="bg-red-500/20 text-red-300">{active.length}</Pill>}
          </button>
        ))}
      </div>

      {tab === "geral" && (
        <div className="space-y-5">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Card title="Status geral" value={health} tone={tone} hint={`Última verificação ${d.lastCheckAt ? relativeTime(d.lastCheckAt) : "nunca"}`} />
            <Card title="Próxima varredura" value={d.nextAuditAt ? new Date(d.nextAuditAt).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" }) : "—"} hint="a cada 5 horas" />
            <Card title="Ocorrências abertas" value={active.length} tone={critical.length ? "bad" : active.length ? "warn" : "ok"} hint={`${critical.length} críticas · ${awaiting.length} aguardando você`} />
            <Card title="IA — últimos 30 dias" value={`US$ ${d.cost.custo_usd_30d.toFixed(2)}`} hint={`${d.cost.investigacoes_30d} investigações · ${(d.cost.tokens_in_30d / 1000).toFixed(0)}k/${(d.cost.tokens_out_30d / 1000).toFixed(0)}k tokens (equivalente; roda no plano Claude)`} />
          </div>
          <div className="grid gap-3 sm:grid-cols-3">
            <Card title="Erros corrigidos" value={fixed} hint="correções publicadas" />
            <Card title="Soluções na memória" value={d.solutions.filter((s) => s.status === "validada" || s.status === "em_producao").length} hint={`de ${d.solutions.length} registradas (só conta com teste aprovado)`} />
            <Card title="Testes das correções" value={`${d.investigations.filter((i) => i.tests_ok === true).length} ✓ · ${d.investigations.filter((i) => i.tests_ok === false).length} ✗`} hint="rodados pelo workflow, não pela IA" />
          </div>

          {(!d.github.configured || !settings.alert_phone) && (
            <div className="rounded-xl border border-amber-500/30 bg-amber-500/5 p-4 text-sm text-amber-200">
              <p className="font-semibold">Falta configurar</p>
              <ul className="mt-1 list-disc space-y-0.5 pl-5 text-amber-100/90">
                {!d.github.configured && <li>OPS_GITHUB_TOKEN na Vercel e CLAUDE_CODE_OAUTH_TOKEN no GitHub: sem eles o monitor funciona, mas o agente não investiga nem corrige.</li>}
                {!settings.alert_phone && <li>Número para os alertas (aba Configuração).</li>}
              </ul>
            </div>
          )}

          <section className="rounded-xl border border-line bg-ink-900">
            <h3 className="flex items-center gap-2 border-b border-line px-4 py-3 font-semibold text-white"><Activity className="h-4 w-4 text-brand-300" /> Checagens agora</h3>
            <ul className="divide-y divide-line">
              {d.checks.map((c) => (
                <li key={c.check_key} className="flex items-start gap-3 px-4 py-2.5 text-sm">
                  {c.status === "ok" ? <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" /> : c.status === "warn" ? <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" /> : <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-red-400" />}
                  <div className="min-w-0 flex-1">
                    <p className="text-slate-200">{c.component} <span className="text-xs text-slate-500">· {c.check_key}</span></p>
                    <p className="text-xs text-slate-400">{c.detail}</p>
                  </div>
                </li>
              ))}
              {!d.checks.length && <li className="px-4 py-6 text-center text-sm text-slate-500">Nenhuma checagem nos últimos minutos. O monitor roda a cada 5 min.</li>}
            </ul>
          </section>
        </div>
      )}

      {tab === "incidentes" && <IncidentList items={d.incidents} onOpen={setOpen} />}

      {tab === "correcoes" && (
        <div className="space-y-2">
          {d.investigations.map((i) => {
            const inc = d.incidents.find((x) => x.id === i.incident_id);
            return (
              <button key={i.id} onClick={() => setOpen(i.incident_id)} className="block w-full rounded-xl border border-line bg-ink-900 p-4 text-left transition hover:border-slate-500">
                <div className="flex flex-wrap items-center gap-2">
                  <p className="font-medium text-white">{inc?.title ?? "Ocorrência"}</p>
                  <Pill className="bg-ink-700 text-slate-300">{i.mode}</Pill>
                  <Pill className="bg-ink-700 text-slate-300">{i.status}</Pill>
                  {i.level && <Pill className={i.level === 1 ? "bg-emerald-500/15 text-emerald-300" : i.level === 2 ? "bg-amber-500/15 text-amber-300" : "bg-red-500/15 text-red-300"}>nível {i.level}</Pill>}
                  {i.tests_ok !== null && <Pill className={i.tests_ok ? "bg-emerald-500/15 text-emerald-300" : "bg-red-500/15 text-red-300"}>testes {i.tests_ok ? "ok" : "falharam"}</Pill>}
                  {i.decision && <Pill className="bg-brand-500/15 text-brand-200">{i.decision}</Pill>}
                  <span className="ml-auto text-xs text-slate-500">{when(i.created_at)}</span>
                </div>
                {i.root_cause && <p className="mt-1 line-clamp-2 text-sm text-slate-400">{i.root_cause}</p>}
              </button>
            );
          })}
          {!d.investigations.length && <p className="py-10 text-center text-sm text-slate-500">Nenhuma investigação ainda.</p>}
        </div>
      )}

      {tab === "memoria" && (
        <div className="space-y-2">
          {d.solutions.map((s) => (
            <div key={s.id} className="rounded-xl border border-line bg-ink-900 p-4 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <p className="font-medium text-white">{s.component}</p>
                <Pill className={s.status === "validada" || s.status === "em_producao" ? "bg-emerald-500/15 text-emerald-300" : "bg-ink-700 text-slate-300"}>{s.status.replace("_", " ")}</Pill>
                <span className="ml-auto text-xs text-slate-500">{when(s.created_at)}</span>
              </div>
              {s.error_message && <p className="mt-1 text-xs text-slate-500">{s.error_message}</p>}
              {s.root_cause && <p className="mt-2 text-slate-300"><b>Causa:</b> {s.root_cause}</p>}
              {s.fix_summary && <p className="mt-1 text-slate-300"><b>Correção:</b> {s.fix_summary}</p>}
              {s.prevention && <p className="mt-1 text-slate-400"><b>Prevenção:</b> {s.prevention}</p>}
              {s.monitor_rule && <p className="mt-1 text-slate-400"><b>Regra de monitoramento sugerida:</b> {s.monitor_rule}</p>}
              <p className="mt-1 text-xs text-slate-500">Arquivos: {s.files.join(", ") || "—"} · versão {s.code_version?.slice(0, 8) ?? "—"} {s.pr_url && <a href={s.pr_url} target="_blank" rel="noopener noreferrer" className="text-brand-300 hover:underline">· PR</a>}</p>
            </div>
          ))}
          {!d.solutions.length && <p className="py-10 text-center text-sm text-slate-500">A memória começa vazia e cresce a cada investigação.</p>}
        </div>
      )}

      {tab === "varreduras" && (
        <div className="space-y-2">
          {d.audits.map((a) => <AuditRow key={a.id} a={a} />)}
          {!d.audits.length && <p className="py-10 text-center text-sm text-slate-500">A primeira varredura roda no próximo horário.</p>}
          <section className="rounded-xl border border-line bg-ink-900">
            <h3 className="border-b border-line px-4 py-3 font-semibold text-white">Trilha de auditoria</h3>
            <ul className="divide-y divide-line text-sm">
              {d.actions.slice(0, 50).map((x) => (
                <li key={x.id} className="flex gap-3 px-4 py-2"><span className="w-32 shrink-0 text-xs text-slate-500">{when(x.at)}</span><span className="text-slate-300">{x.action.replace(/_/g, " ")}</span></li>
              ))}
            </ul>
          </section>
        </div>
      )}

      {tab === "config" && <Config d={{ ...d, settings }} reload={load} />}

      {open && <IncidentDetail id={open} onClose={() => setOpen(null)} onChanged={load} />}
    </div>
  );
}

function IncidentList({ items, onOpen }: { items: Incident[]; onOpen: (id: string) => void }) {
  const [filter, setFilter] = useState<"ativos" | "todos" | "criticos" | "aguardando">("ativos");
  const list = items.filter((i) => filter === "todos" || (filter === "ativos" ? ACTIVE.includes(i.status) : filter === "criticos" ? i.severity === "critica" : i.status === "aguardando_aprovacao"));
  return (
    <div className="space-y-3">
      <div className="flex gap-1.5 text-xs">
        {(["ativos", "aguardando", "criticos", "todos"] as const).map((f) => (
          <button key={f} onClick={() => setFilter(f)} className={cn("rounded-full border px-3 py-1", filter === f ? "border-brand-500 bg-brand-500/15 text-white" : "border-line text-slate-400")}>{f === "aguardando" ? "aguardando aprovação" : f}</button>
        ))}
      </div>
      {list.map((i) => (
        <button key={i.id} onClick={() => onOpen(i.id)} className="block w-full rounded-xl border border-line bg-ink-900 p-4 text-left transition hover:border-slate-500">
          <div className="flex flex-wrap items-center gap-2">
            <Pill className={SEV[i.severity]}>{i.severity}</Pill>
            <p className="font-medium text-white">{i.synthetic ? "TESTE · " : i.fingerprint.startsWith("check:ensaio.") ? "ENSAIO · " : ""}{i.title}</p>
            <Pill className="bg-ink-700 text-slate-300">{STATUS[i.status] ?? i.status}</Pill>
            {i.reopened > 0 && <Pill className="bg-fuchsia-500/15 text-fuchsia-300">reincidente</Pill>}
            <span className="ml-auto text-xs text-slate-500">{relativeTime(i.last_seen)}</span>
          </div>
          <p className="mt-1 text-xs text-slate-400">{i.component} · {i.occurrences}× · desde {when(i.first_seen)}</p>
          {i.message && <p className="mt-1 line-clamp-2 text-sm text-slate-400">{i.message}</p>}
        </button>
      ))}
      {!list.length && <p className="py-10 text-center text-sm text-slate-500">Nada aqui.</p>}
    </div>
  );
}

function AuditRow({ a }: { a: { id: string; started_at: string; finished_at: string | null; status: string; step: number; report: Row } }) {
  const [show, setShow] = useState(false);
  const r = a.report as { status_geral?: string; comparacao?: { metrica: string; ultimas_5h: number; media_5h: number; alerta: string | null }[]; erros_5h?: { origem: string; vezes: number; mensagem: string }[]; investigacoes?: Row[]; recorrentes?: { title: string; vezes: number }[] };
  return (
    <div className="rounded-xl border border-line bg-ink-900 p-4 text-sm">
      <button onClick={() => setShow(!show)} className="flex w-full flex-wrap items-center gap-2 text-left">
        <p className="font-medium text-white">{when(a.started_at)}</p>
        <Pill className="bg-ink-700 text-slate-300">{a.status}{a.status === "rodando" ? ` · etapa ${a.step + 1}/7` : ""}</Pill>
        {r.status_geral && <Pill className={r.status_geral === "saudável" ? "bg-emerald-500/15 text-emerald-300" : "bg-amber-500/15 text-amber-300"}>{r.status_geral}</Pill>}
        <span className="ml-auto text-xs text-slate-500">{show ? "fechar" : "ver relatório"}</span>
      </button>
      {show && (
        <div className="mt-3 space-y-3 text-xs text-slate-300">
          {r.comparacao && <div><p className="label">Atual × esperado (5 h)</p>{r.comparacao.map((c) => <p key={c.metrica}>{c.metrica.replace(/_/g, " ")}: {c.ultimas_5h} (média {c.media_5h}){c.alerta ? <b className="text-amber-300"> · {c.alerta}</b> : null}</p>)}</div>}
          {!!r.erros_5h?.length && <div><p className="label">Erros nas últimas 5 h</p>{r.erros_5h.map((e, n) => <p key={n}>{e.vezes}× {e.origem}: {e.mensagem}</p>)}</div>}
          {!!r.recorrentes?.length && <div><p className="label">Recorrentes (7 dias)</p>{r.recorrentes.map((e, n) => <p key={n}>{e.vezes}× {e.title}</p>)}</div>}
          {!!r.investigacoes?.length && <div><p className="label">Investigações acionadas</p>{r.investigacoes.map((e, n) => <p key={n}>{String(e.incidente)} {e.erro ? `— ${String(e.erro)}` : `(${String(e.modo)})`}</p>)}</div>}
          {typeof (r as Row).investigacao_motivo === "string" && <p className="text-amber-300">{String((r as Row).investigacao_motivo)}</p>}
        </div>
      )}
    </div>
  );
}

function IncidentDetail({ id, onClose, onChanged }: { id: string; onClose: () => void; onChanged: () => void }) {
  const [d, setD] = useState<{ incident: Incident; investigations: Investigation[]; solutions: Solution[]; checks: Row[]; errors: Row[]; actions: Row[] } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const load = useCallback(async () => {
    try { setD(await api(`/api/ops/incidents/${id}`)); } catch (e) { toast.error((e as Error).message); }
  }, [id]);
  useEffect(() => { const t = setTimeout(() => void load(), 0); return () => clearTimeout(t); }, [load]);

  async function act(url: string, action: string, msg: string, confirmText?: string) {
    if (confirmText && !confirm(confirmText)) return;
    setBusy(action);
    try { await api(url, { method: "POST", body: JSON.stringify({ action }) }); toast.success(msg); await load(); onChanged(); }
    catch (e) { toast.error((e as Error).message); } finally { setBusy(null); }
  }

  // Rollback em dois passos: "Solicitar reversão" só registra e mostra o que será revertido;
  // o GitHub só é acionado em "Confirmar publicação da reversão" (até 15 min depois).
  const [rb, setRb] = useState<Investigation | null>(null);
  async function requestRollback(v: Investigation) {
    setBusy("solicitar_reversao");
    try {
      await api(`/api/ops/investigations/${v.id}`, { method: "POST", body: JSON.stringify({ action: "solicitar_reversao" }) });
      setRb({ ...v, rollback_status: "aguardando_confirmacao", rollback_requested_at: new Date().toISOString() });
      await load();
    } catch (e) { toast.error((e as Error).message); } finally { setBusy(null); }
  }
  async function rollbackStep(action: "confirmar_reversao" | "cancelar_reversao") {
    if (!rb) return;
    setBusy(action);
    try {
      await api(`/api/ops/investigations/${rb.id}`, { method: "POST", body: JSON.stringify({ action }) });
      toast.success(action === "confirmar_reversao" ? "Reversão enviada ao GitHub (PR + CI antes do merge)" : "Reversão cancelada");
      setRb(null); await load(); onChanged();
    } catch (e) { toast.error((e as Error).message); } finally { setBusy(null); }
  }

  const inc = d?.incident;
  return (
    <>
    {rb && (
      <Modal open onClose={() => setRb(null)} title="Confirmar a reversão"
        footer={<>
          <Button variant="ghost" onClick={() => void rollbackStep("cancelar_reversao")} loading={busy === "cancelar_reversao"}>Cancelar reversão</Button>
          <Button onClick={() => void rollbackStep("confirmar_reversao")} loading={busy === "confirmar_reversao"}><RotateCcw className="h-4 w-4" /> Confirmar publicação da reversão</Button>
        </>}>
        <div className="space-y-2 text-sm">
          <p className="text-slate-300">Isto vai desfazer a correção abaixo em produção. Nada foi enviado ao GitHub ainda.</p>
          <p className="text-slate-400"><b>Versão:</b> {inc?.title ?? "—"}</p>
          <p className="text-slate-400"><b>Commit publicado (será revertido):</b> <code>{rb.merged_sha ?? "—"}</code></p>
          <p className="text-slate-400"><b>Commit que foi testado:</b> <code>{rb.tested_sha ?? "—"}</code></p>
          {rb.pr_url && <a href={rb.pr_url} target="_blank" rel="noopener noreferrer" className="text-xs text-brand-300 hover:underline">PR original</a>}
          <p className="text-slate-400"><b>Arquivos que voltam ao estado anterior:</b></p>
          <ul className="list-disc pl-5 text-xs text-slate-400">{(rb.files ?? []).map((f) => <li key={f}><code>{f}</code></li>)}</ul>
          <p className="text-xs text-slate-500">Pedido em {when(rb.rollback_requested_at ?? null)} · vale por 15 minutos. Ao confirmar, o GitHub cria a reversão numa branch, abre um PR, espera a CI obrigatória e só então faz o merge.</p>
        </div>
      </Modal>
    )}
    <Modal open onClose={onClose} wide title={inc ? `${inc.synthetic ? "TESTE · " : ""}${inc.title}` : "Ocorrência"}
      footer={inc && (
        <>
          {ACTIVE.includes(inc.status) && <Button variant="ghost" onClick={() => void act(`/api/ops/incidents/${id}`, "ignorar", "Ocorrência ignorada")} loading={busy === "ignorar"}>Ignorar</Button>}
          {!ACTIVE.includes(inc.status) && <Button variant="ghost" onClick={() => void act(`/api/ops/incidents/${id}`, "reabrir", "Ocorrência reaberta")} loading={busy === "reabrir"}>Reabrir</Button>}
          {inc.status === "aberto" && <Button onClick={() => void act(`/api/ops/incidents/${id}`, "investigar", "Investigação enviada ao GitHub")} loading={busy === "investigar"}><FlaskConical className="h-4 w-4" /> Investigar agora</Button>}
        </>
      )}>
      {!d || !inc ? <div className="flex justify-center py-8"><Spinner /></div> : (
        <div className="space-y-4 text-sm">
          <div className="flex flex-wrap gap-2">
            <Pill className={SEV[inc.severity]}>{inc.severity}</Pill>
            <Pill className="bg-ink-700 text-slate-300">{STATUS[inc.status] ?? inc.status}</Pill>
            <Pill className="bg-ink-700 text-slate-300">nível {inc.level}</Pill>
            <Pill className="bg-ink-700 text-slate-300">{inc.occurrences}×</Pill>
          </div>
          <div>
            <p className="label">O que aconteceu</p>
            <p className="text-slate-300">{inc.component}: {inc.message}</p>
            <p className="mt-1 text-xs text-slate-500">Primeira vez {when(inc.first_seen)} · última {when(inc.last_seen)}{inc.reopened ? ` · ${inc.reopened} vez(es) antes em 7 dias` : ""}</p>
          </div>

          {d.investigations.map((v) => (
            <div key={v.id} className="space-y-2 rounded-lg border border-line bg-ink-850 p-3">
              <div className="flex flex-wrap items-center gap-2">
                <p className="font-medium text-white">Investigação ({v.mode})</p>
                <Pill className="bg-ink-700 text-slate-300">{v.status}</Pill>
                {v.level && <Pill className="bg-ink-700 text-slate-300">nível {v.level}</Pill>}
                {v.tests_ok !== null && <Pill className={v.tests_ok ? "bg-emerald-500/15 text-emerald-300" : "bg-red-500/15 text-red-300"}>testes {v.tests_ok ? "passaram" : "falharam"}</Pill>}
                {v.decision && <Pill className="bg-brand-500/15 text-brand-200">{v.decision}</Pill>}
                <span className="ml-auto text-xs text-slate-500">{when(v.created_at)}</span>
              </div>
              {v.root_cause && <p className="text-slate-300"><b>Causa identificada:</b> {v.root_cause}</p>}
              {v.plan && <p className="whitespace-pre-wrap text-slate-400"><b>Plano:</b> {v.plan}</p>}
              {v.level_reason && <p className="text-xs text-slate-500">Nível: {v.level_reason}</p>}
              {v.tested_sha && <p className="text-xs text-slate-500">Commit testado: <code>{v.tested_sha.slice(0, 12)}</code>{v.merged_sha ? <> · publicado como <code>{v.merged_sha.slice(0, 12)}</code></> : null}</p>}
              {v.rejected && <p className="text-xs text-red-300">Patch recusado pela validação: {v.rejected}</p>}
              {v.invalid_reason && <p className="text-xs text-amber-300">Aprovação invalidada: {v.invalid_reason}</p>}
              {v.revert_pr_url && <a href={v.revert_pr_url} target="_blank" rel="noopener noreferrer" className="text-xs text-brand-300 hover:underline">PR da reversão</a>}
              {!!v.files?.length && <p className="text-xs text-slate-400">Arquivos alterados: {v.files.join(", ")}</p>}
              {v.tests_output && <details><summary className="cursor-pointer text-xs text-slate-400">Saída dos testes</summary><pre className="mt-1 max-h-60 overflow-auto rounded bg-ink-900 p-2 text-[11px] text-slate-400">{v.tests_output}</pre></details>}
              <div className="flex flex-wrap items-center gap-3 text-xs">
                {v.pr_url && <a href={v.pr_url} target="_blank" rel="noopener noreferrer" className="flex items-center gap-1 text-brand-300 hover:underline"><GitPullRequest className="h-3.5 w-3.5" /> PR</a>}
                {v.run_url && <a href={v.run_url} target="_blank" rel="noopener noreferrer" className="flex items-center gap-1 text-brand-300 hover:underline"><ExternalLink className="h-3.5 w-3.5" /> Execução</a>}
                {v.cost_usd !== null && <span className="text-slate-500">{((v.tokens_in ?? 0) / 1000).toFixed(0)}k/{((v.tokens_out ?? 0) / 1000).toFixed(0)}k tokens · US$ {Number(v.cost_usd).toFixed(2)}</span>}
              </div>
              {v.publish_status && PUBLISH[v.publish_status] && <p className="text-xs text-slate-400">Publicação: {PUBLISH[v.publish_status]}{v.publish_error ? ` — ${v.publish_error}` : ""}</p>}
              {v.rollback_status && ROLLBACK[v.rollback_status] && <p className="text-xs text-slate-400">Reversão: {ROLLBACK[v.rollback_status]}</p>}
              {v.status === "concluida" && v.tests_ok && v.pr_url && !v.decision && v.publish_status !== "em_andamento" && !(v.publish_status === "pendente" && !v.publish_stale) && (
                <div className="flex gap-2 pt-1">
                  <Button size="sm" onClick={() => void act(`/api/ops/investigations/${v.id}`, "aprovar", "Publicação pedida ao GitHub", `Publicar o commit testado ${v.tested_sha?.slice(0, 8) ?? ""} (nível ${v.level})? O GitHub confere se o PR ainda é exatamente esse commit e se a CI está verde antes do merge. A Vercel coloca no ar em ~2 min.`)} loading={busy === "aprovar"}>Aprovar e publicar</Button>
                  <Button size="sm" variant="outline" onClick={() => void act(`/api/ops/investigations/${v.id}`, "rejeitar", "Correção rejeitada")} loading={busy === "rejeitar"}>Rejeitar</Button>
                </div>
              )}
              {v.decision === "aprovada" && v.merged_sha && (!v.rollback_status || ["falhou", "cancelado"].includes(v.rollback_status)) && (
                <Button size="sm" variant="outline" onClick={() => void requestRollback(v)} loading={busy === "solicitar_reversao"}><RotateCcw className="h-3.5 w-3.5" /> Solicitar reversão</Button>
              )}
              {v.rollback_status === "aguardando_confirmacao" && (
                <Button size="sm" variant="outline" onClick={() => setRb(v)}><RotateCcw className="h-3.5 w-3.5" /> Revisar reversão pendente</Button>
              )}
            </div>
          ))}

          {!!d.errors.length && (
            <div><p className="label">Amostras do erro (já sem dados de cliente)</p>
              {d.errors.slice(0, 5).map((e, n) => <p key={n} className="text-xs text-slate-400">{when(String(e.at))} · {String(e.message)}</p>)}
            </div>
          )}
          {!!d.checks.length && (
            <div><p className="label">Histórico da checagem</p>
              <div className="flex flex-wrap gap-1">{d.checks.slice().reverse().map((c, n) => <span key={n} title={`${when(String(c.ran_at))}: ${String(c.detail ?? "")}`} className={cn("h-3 w-3 rounded-sm", c.status === "ok" ? "bg-emerald-500/60" : c.status === "warn" ? "bg-amber-400/70" : "bg-red-500/70")} />)}</div>
            </div>
          )}
          {!!d.actions.length && (
            <div><p className="label">Trilha</p>
              {d.actions.map((x, n) => <p key={n} className="text-xs text-slate-400">{when(String(x.at))} · {String(x.action).replace(/_/g, " ")}</p>)}
            </div>
          )}
        </div>
      )}
    </Modal>
    </>
  );
}

function Config({ d, reload }: { d: Overview & { settings: Settings }; reload: () => Promise<void> }) {
  const [s, setS] = useState(d.settings);
  const [busy, setBusy] = useState<string | null>(null);
  const [now] = useState(() => Date.now());
  const canAuto = new Date(d.settings.auto_publish_after).getTime() <= now;

  async function save() {
    setBusy("save");
    try {
      await api("/api/ops/settings", { method: "PUT", body: JSON.stringify({ enabled: s.enabled, alert_phone: s.alert_phone || null, alert_channel_id: s.alert_channel_id || null, auto_publish_level1: s.auto_publish_level1, max_investigations_per_day: s.max_investigations_per_day }) });
      toast.success("Configuração salva"); await reload();
    } catch (e) { toast.error((e as Error).message); } finally { setBusy(null); }
  }
  const [token, setToken] = useState<{ ok: boolean; problems: string[]; results: { label: string; status: number; verdict: string }[] } | null | "nao">(null);
  async function checkToken() {
    setBusy("token");
    try {
      const r = await api<{ configured: boolean; report: { ok: boolean; problems: string[]; results: { label: string; status: number; verdict: string }[] } | null }>("/api/ops/selftest", { method: "POST", body: JSON.stringify({ kind: "token" }) });
      setToken(r.configured && r.report ? r.report : "nao");
    } catch (e) { toast.error((e as Error).message); } finally { setBusy(null); }
  }
  async function test(kind: "alerta" | "falha" | "ensaio" | "encerrar_ensaio") {
    setBusy(kind);
    try {
      const r = await api<{ sent?: boolean; incident?: { title: string } | null }>("/api/ops/selftest", { method: "POST", body: JSON.stringify({ kind }) });
      if (kind === "alerta") { if (r.sent) toast.success("Alerta de teste enviado"); else toast.error("Não enviou: confira o número e o canal"); }
      else if (kind === "falha") toast.success(r.incident ? "Falha controlada detectada: ocorrência de TESTE aberta" : "O monitor não abriu a ocorrência");
      else if (kind === "ensaio") toast.success(r.incident ? "Ensaio iniciado: ocorrência ENSAIO aberta (veja Ocorrências)" : "O monitor não abriu a ocorrência de ensaio");
      else toast.success("Ensaio encerrado");
      await reload();
    } catch (e) { toast.error((e as Error).message); } finally { setBusy(null); }
  }

  return (
    <div className="space-y-5">
      <section className="space-y-3 rounded-xl border border-line bg-ink-900 p-4">
        <label className="flex items-center gap-3 text-sm text-slate-200">
          <input type="checkbox" checked={s.enabled} onChange={(e) => setS({ ...s, enabled: e.target.checked })} /> Central ligada (monitor, varredura e alertas)
        </label>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="WhatsApp para os alertas (com DDI e DDD)" hint="Ex.: 5585999003908">
            <input className="field" inputMode="numeric" value={s.alert_phone ?? ""} onChange={(e) => setS({ ...s, alert_phone: e.target.value.replace(/\D/g, "") || null })} />
          </Field>
          <Field label="Canal que envia os alertas" hint="Padrão: o número da cobrança de parceiros">
            <select className="field" value={s.alert_channel_id ?? ""} onChange={(e) => setS({ ...s, alert_channel_id: e.target.value || null })}>
              <option value="">Número da cobrança de parceiros</option>
              {d.channels.filter((c) => c.provider !== "instagram").map((c) => <option key={c.id} value={c.id}>{c.name} ({c.provider}{c.status !== "connected" ? ", desconectado" : ""})</option>)}
            </select>
          </Field>
          <Field label="Máximo de investigações por dia" hint="Controla o uso do plano Claude">
            <input className="field" type="number" min={0} max={20} value={s.max_investigations_per_day} onChange={(e) => setS({ ...s, max_investigations_per_day: Math.max(0, Math.min(20, Number(e.target.value) || 0)) })} />
          </Field>
        </div>
        <label className={cn("flex items-start gap-3 text-sm", canAuto ? "text-slate-200" : "text-slate-500")}>
          <input type="checkbox" disabled={!canAuto && !s.auto_publish_level1} checked={s.auto_publish_level1} onChange={(e) => setS({ ...s, auto_publish_level1: e.target.checked })} className="mt-0.5" />
          <span>Publicar sozinho correções de nível 1 (baixo risco, com teste novo e todos os testes aprovados).
            {!canAuto && <span className="block text-xs">Liberado a partir de {new Date(d.settings.auto_publish_after).toLocaleDateString("pt-BR")} — até lá, tudo passa pela sua aprovação.</span>}</span>
        </label>
        <div className="flex justify-end"><Button onClick={() => void save()} loading={busy === "save"}>Salvar</Button></div>
      </section>

      <section className="space-y-3 rounded-xl border border-line bg-ink-900 p-4 text-sm">
        <h3 className="font-semibold text-white">Testes controlados</h3>
        <p className="text-slate-400">Não mexem em dados reais. A falha controlada grava 3 erros de teste e roda o monitor na hora: deve abrir uma ocorrência marcada TESTE e mandar o alerta. Ela some sozinha em 1 hora.</p>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={() => void test("alerta")} loading={busy === "alerta"}>Enviar alerta de teste</Button>
          <Button variant="outline" onClick={() => void test("falha")} loading={busy === "falha"}><FlaskConical className="h-4 w-4" /> Simular falha controlada</Button>
        </div>
        <div className="space-y-2 border-t border-line pt-3">
          <p className="font-medium text-slate-200">Ensaio completo do agente</p>
          <p className="text-slate-400">Usa a função isolada <code>src/lib/ensaio/ensaio.ts</code>, que nenhuma tela usa e tem um defeito proposital. Abre uma ocorrência ENSAIO; ao clicar em &ldquo;Investigar agora&rdquo;, o agente gera o patch, o GitHub testa, abre o PR, você aprova, o merge acontece e dá para testar o rollback. Só altera essa função e os testes.</p>
          {d.settings.rehearsal_until && new Date(d.settings.rehearsal_until).getTime() > now && <p className="text-xs text-amber-300">Ensaio ativo até {when(d.settings.rehearsal_until)}.</p>}
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => void test("ensaio")} loading={busy === "ensaio"}>Iniciar ensaio completo</Button>
            <Button variant="ghost" onClick={() => void test("encerrar_ensaio")} loading={busy === "encerrar_ensaio"}>Encerrar ensaio</Button>
          </div>
        </div>
      </section>

      <section className="space-y-2 rounded-xl border border-line bg-ink-900 p-4 text-sm text-slate-400">
        <h3 className="font-semibold text-white">Agente no GitHub ({d.github.repo})</h3>
        <p>Status: {d.github.configured ? <b className="text-emerald-300">conectado</b> : <b className="text-amber-300">falta o OPS_GITHUB_TOKEN na Vercel</b>}</p>
        <p>O agente roda em GitHub Actions com o Claude Code e o token do seu plano (segredo <code>CLAUDE_CODE_OAUTH_TOKEN</code> no repositório). O modelo vem da variável <code>OPS_MODEL</code> do repositório (vazio = padrão do Claude Code).</p>
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="outline" onClick={() => void checkToken()} loading={busy === "token"}><ShieldCheck className="h-4 w-4" /> Verificar permissões do token</Button>
          {token === "nao" && <span className="text-xs text-amber-300">Token não configurado.</span>}
          {token && token !== "nao" && <span className={cn("text-xs", token.ok ? "text-emerald-300" : "text-red-300")}>{token.ok ? "OK: só dispara workflows." : token.problems.join(" · ")}</span>}
        </div>
        {token && token !== "nao" && (
          <ul className="text-xs text-slate-500">{token.results.map((r) => <li key={r.label}>{r.label}: <b>{r.verdict}</b> ({r.status})</li>)}</ul>
        )}
        <p><code>OPS_GITHUB_TOKEN</code>: token fine-grained só deste repositório, com uma única permissão — <b>Actions: Read and write</b> (Metadata: Read vem junto). Sem Contents, sem Pull requests, sem Administration: a Central só dispara os workflows; quem abre PR, publica e reverte são eles, pela proteção da main.</p>
        <p>Nunca publicado sem você: pagamentos, autenticação/permissões, credenciais, migração destrutiva, a própria Central e qualquer problema crítico (só diagnóstico).</p>
      </section>
    </div>
  );
}
