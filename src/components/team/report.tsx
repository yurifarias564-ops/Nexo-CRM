"use client";
import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "next/navigation";
import { AlertTriangle, CheckCircle2, Printer, Star, Target, Zap } from "lucide-react";
import { cn } from "@/lib/utils";
import {
  addDays, conv, fmtDay, fmtDayFull, goalFor, metricApplies, pct, todayIn, totals, weekdaysBetween,
  type TeamMetric, type TeamNote, type TeamSale, type TeamSeller, type TeamValue,
} from "@/lib/team";
import { browserTz, fetchNotes, fetchSales, fetchValues, loadBaseSb, type TeamBase } from "./data";

/**
 * Relatório mensal de desempenho comercial, gerado com um clique pelo Painel do
 * gestor: resumo executivo, funil, linha do tempo, gargalos, pontos positivos,
 * métricas por pessoa e plano de ação. Tudo calculado dos dados do checklist.
 */
type Data = { base: TeamBase; values: TeamValue[]; sales: TeamSale[]; notes: TeamNote[] };
const dow = (d: string) => new Date(`${d}T12:00:00Z`).getUTCDay();
const isWeekend = (d: string) => dow(d) === 0 || dow(d) === 6;
const f1 = (n: number | null) => (n === null ? "—" : `${n.toLocaleString("pt-BR", { maximumFractionDigits: 1 })}%`);
const n0 = (n: number) => n.toLocaleString("pt-BR", { maximumFractionDigits: 2 });
const listPt = (a: string[]) => (a.length <= 1 ? a.join("") : `${a.slice(0, -1).join(", ")} e ${a[a.length - 1]}`);

export function TeamReport() {
  const q = useSearchParams();
  const org = q.get("org") ?? "";
  const from = q.get("from") ?? "";
  const toParam = q.get("to") ?? "";
  const label = q.get("label") ?? "";
  const name = q.get("name") ?? "";
  const [tz] = useState(browserTz);
  const [today] = useState(() => todayIn(browserTz()));
  const to = toParam > today ? today : toParam;
  const [data, setData] = useState<Data | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (!org || !from || !to) return;
    let alive = true;
    Promise.all([loadBaseSb(org), fetchValues(org, from, to, tz), fetchSales(org, from, to), fetchNotes(org, from, to)])
      .then(([base, values, sales, notes]) => { if (alive) setData({ base, values, sales, notes }); })
      .catch((e: Error) => { if (alive) setErr(e.message || "Não foi possível montar o relatório"); });
    return () => { alive = false; };
  }, [org, from, to, tz]);

  if (!org || !from || !toParam) return <Shell><p className="p-10 text-center">Abra o relatório pelo botão “Gerar relatório” no Painel do gestor.</p></Shell>;
  if (err) return <Shell><p className="p-10 text-center text-red-600">{err}</p></Shell>;
  if (!data) return <Shell><p className="p-10 text-center text-slate-500">Montando o relatório…</p></Shell>;
  return <Shell><Body d={data} from={from} to={to} periodTo={toParam} label={label} name={name} today={today} /></Shell>;
}

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-dvh bg-slate-50 text-slate-900 print:bg-white" style={{ colorScheme: "light" }}>
      <style>{"@media print{@page{size:A4;margin:12mm}.rp-card{break-inside:avoid}}"}</style>
      <div className="mx-auto max-w-5xl space-y-6 p-4 md:p-8">{children}</div>
    </div>
  );
}

function Body({ d, from, to, periodTo, label, name, today }: { d: Data; from: string; to: string; periodTo: string; label: string; name: string; today: string }) {
  const { base, values, sales, notes } = d;
  const ms = useMemo(() => base.metrics.filter((m) => m.active).sort((a, b) => a.position - b.position), [base.metrics]);
  const T = useMemo(() => totals(values), [values]);
  const manualIds = useMemo(() => new Set(ms.filter((m) => m.source === "manual").map((m) => m.id)), [ms]);
  const people: TeamSeller[] = base.sellers.filter((s) => s.active || values.some((v) => v.seller_id === s.id && v.value > 0));
  const get = (sid: string, mid: string) => T.get(`${sid}:${mid}`) ?? 0;
  const team = (m: TeamMetric) => people.reduce((a, s) => a + get(s.id, m.id), 0);
  const goalOf = (m: TeamMetric, s: TeamSeller) => (metricApplies(m, s) ? goalFor(base.goals, m, s.id).monthly : null);
  const teamGoal = (m: TeamMetric) => { const g = people.map((s) => goalOf(m, s)); return g.some((x) => x) ? g.reduce<number>((a, x) => a + (x ?? 0), 0) : null; };
  const parentOf = (m: TeamMetric) => (m.result_of ? ms.find((x) => x.id === m.result_of) ?? null : null);

  // Linha do tempo: dias do período até hoje
  const days: string[] = []; for (let x = from; x <= to; x = addDays(x, 1)) days.push(x);
  const activeDay = new Set(values.filter((v) => v.value > 0 && manualIds.has(v.metric_id)).map((v) => v.day));
  const saleDay = new Map<string, TeamSale[]>(); for (const s of sales) saleDay.set(s.day, [...(saleDay.get(s.day) ?? []), s]);
  const workdays = days.filter((x) => !isWeekend(x));
  const gapDays = workdays.filter((x) => !activeDay.has(x) && !saleDay.has(x) && x < today);
  let streak = 0, best = 0, bestFrom = "", cur = 0, curFrom = "";
  for (const x of workdays) { if (x >= today) break; if (!activeDay.has(x) && !saleDay.has(x)) { if (!cur) curFrom = x; cur++; if (cur > best) { best = cur; bestFrom = curFrom; } } else cur = 0; }
  streak = best;
  const filled = (s: TeamSeller) => new Set(values.filter((v) => v.seller_id === s.id && v.value > 0 && manualIds.has(v.metric_id)).map((v) => v.day)).size;

  // Indicadores principais
  const tops = ms.filter((m) => !m.result_of && m.unit === "count" && teamGoal(m));
  const pace = Math.max(1, weekdaysBetween(from, to)) / Math.max(1, weekdaysBetween(from, periodTo));
  const adher = tops.map((m) => ({ m, done: team(m), goal: teamGoal(m)!, p: pct(team(m), teamGoal(m)) ?? 0 })).sort((a, b) => a.p - b.p);
  const worst = adher[0]; const bestM = adher[adher.length - 1];
  const results = ms.filter((m) => m.result_of).map((m) => ({ m, p: parentOf(m)!, r: team(m), done: parentOf(m) ? team(parentOf(m)!) : 0 })).filter((x) => x.p);
  const salesBySeller = new Map<string, number>(); for (const s of sales) salesBySeller.set(s.seller_id, (salesBySeller.get(s.seller_id) ?? 0) + 1);
  const nameOf = (id: string | null) => base.sellers.find((s) => s.id === id)?.name ?? "—";
  const channels = [...new Set(sales.map((s) => s.channel || "Sem canal"))];
  const topSeller = [...salesBySeller].sort((a, b) => b[1] - a[1])[0];

  // Gargalos (do mais grave ao menos grave)
  type G = { sev: "CRÍTICO" | "ALTO"; title: string; text: string; tag: string; impact: number };
  const gs: G[] = [];
  if (streak >= 3) gs.push({ sev: "CRÍTICO", title: `Apagão de ${streak} dias úteis sem registro`, text: `A partir de ${fmtDay(bestFrom)} ninguém lançou nada no checklist. Nesses dias a gestão fica sem dados para cobrar nem corrigir.`, tag: "Impacto na gestão", impact: Math.min(100, Math.round((100 * streak) / Math.max(1, workdays.length))) + 40 });
  for (const r of results) {
    const c = conv(r.r, r.done);
    if (r.done >= 3 && c !== null && c < 30) gs.push({ sev: "CRÍTICO", title: `${r.m.name} travado`, text: `De ${r.done} ${r.p.name.toLowerCase()}, só ${r.r} viraram ${r.m.name.toLowerCase()} (${f1(c)}).`, tag: "Perda de conversão", impact: 100 - Math.round(c) });
  }
  for (const s of people) {
    const zero = tops.filter((m) => metricApplies(m, s) && get(s.id, m.id) === 0 && team(m) > 0).map((m) => m.name.toLowerCase());
    if (zero.length) gs.push({ sev: zero.length >= 3 ? "CRÍTICO" : "ALTO", title: `${s.name} zerado em ${zero.length} indicador${zero.length > 1 ? "es" : ""}`, text: `Não registrou nada em ${listPt(zero.slice(0, 4))} no período.`, tag: "Impacto em resultado", impact: Math.min(95, 50 + 10 * zero.length) });
  }
  for (const a of adher.slice(0, 2)) if (a.p < 30) gs.push({ sev: a.p < 15 ? "CRÍTICO" : "ALTO", title: `${a.m.name} muito abaixo da meta`, text: `${n0(a.done)} de ${n0(a.goal)} (${f1(a.p)})${pace < 0.98 ? ` — no ritmo do período, o esperado até aqui seria cerca de ${f1(Math.round(100 * pace))}` : " no período fechado"}.`, tag: "Execução da rotina", impact: Math.round(100 - a.p) });
  if (!notes.length) gs.push({ sev: "ALTO", title: "Bloco de notas sem nenhum registro", text: "Nenhuma observação de ligação ou atendimento no período: sem objeções, valores ou motivos, a gestão não consegue corrigir o discurso.", tag: "Perda de inteligência comercial", impact: 75 });
  gs.sort((a, b) => (a.sev === b.sev ? b.impact - a.impact : a.sev === "CRÍTICO" ? -1 : 1));
  const gargalos = gs.slice(0, 5);

  // Pontos positivos
  const goodConv = results.map((r) => ({ ...r, c: conv(r.r, r.done) })).filter((r) => r.c !== null && r.c >= 30).sort((a, b) => (b.c ?? 0) - (a.c ?? 0));
  const leaders = tops.map((m) => { const s = [...people].sort((a, b) => get(b.id, m.id) - get(a.id, m.id))[0]; return s && get(s.id, m.id) > 0 ? { m, s, v: get(s.id, m.id) } : null; }).filter(Boolean) as { m: TeamMetric; s: TeamSeller; v: number }[];

  // Resumo executivo
  const regDays = workdays.filter((x) => x < today || x === today).filter((x) => activeDay.has(x)).length;
  const elapsed = workdays.filter((x) => x <= today).length;
  const resumo = [
    `Em ${label || `${fmtDay(from)} a ${fmtDay(periodTo)}`}, a equipe registrou atividade em ${regDays} de ${elapsed} dias úteis`,
    sales.length ? ` e fechou ${sales.length} venda${sales.length > 1 ? "s" : ""}${topSeller ? ` (${topSeller[1] === sales.length ? "todas" : topSeller[1]} de ${nameOf(topSeller[0])})` : ""}${channels.length > 1 ? `, vindas de ${channels.length} canais diferentes` : ""}.` : ", sem nenhuma venda registrada.",
    goodConv[0] ? ` Quando o processo é executado, ele converte: ${goodConv[0].m.name.toLowerCase()} chegou a ${f1(goodConv[0].c)} sobre ${goodConv[0].p.name.toLowerCase()}.` : "",
    worst ? ` O maior gargalo está em ${worst.m.name.toLowerCase()}: ${n0(worst.done)} de ${n0(worst.goal)} (${f1(worst.p)} da meta).` : "",
    streak >= 3 ? ` Além disso, houve ${streak} dias úteis seguidos sem nenhum lançamento a partir de ${fmtDay(bestFrom)}, o que deixa a gestão sem controle.` : "",
  ].join("");

  const [view, setView] = useState<string>("team");
  const val = (m: TeamMetric) => (view === "team" ? team(m) : get(view, m.id));
  const gl = (m: TeamMetric) => { if (view === "team") return teamGoal(m); const s = people.find((x) => x.id === view); return s ? goalOf(m, s) : null; };
  const funnel = ms.filter((m) => m.unit === "count");

  return (
    <>
      <div className="flex items-center justify-between gap-3 print:hidden">
        <p className="text-sm text-slate-500">Gerado em {fmtDayFull(today)} com os dados do checklist.</p>
        <button onClick={() => window.print()} className="inline-flex items-center gap-2 rounded-lg bg-red-600 px-4 py-2 text-sm font-semibold text-white hover:bg-red-500"><Printer className="h-4 w-4" /> Salvar em PDF</button>
      </div>

      {/* Cabeçalho */}
      <section className="rp-card overflow-hidden rounded-2xl border border-slate-200 bg-white">
        <div className="h-1.5 bg-gradient-to-r from-slate-900 via-red-600 to-orange-500" />
        <div className="flex flex-wrap items-start justify-between gap-4 p-6">
          <div>
            <span className="inline-flex items-center gap-1.5 rounded-full bg-red-50 px-2.5 py-1 text-[11px] font-bold uppercase tracking-wide text-red-700">● Relatório executivo para diretoria</span>
            <h1 className="mt-3 text-3xl font-extrabold leading-tight tracking-tight">Relatório de Desempenho Comercial — <span className="text-red-600">{name}</span></h1>
            <p className="mt-2 text-sm text-slate-500">{label} · Equipe avaliada: <b className="text-slate-800">{listPt(people.map((s) => s.name))}</b></p>
          </div>
          <div className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 text-right text-sm">
            <p className="text-[11px] font-semibold uppercase text-slate-500">Período analisado</p>
            <p className="font-bold">{fmtDayFull(from)} a {fmtDayFull(periodTo)}</p>
            {to < periodTo && <p className="text-xs text-amber-600">dados até {fmtDayFull(to)} (em andamento)</p>}
          </div>
        </div>
      </section>

      {/* Cartões */}
      <section className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Kpi tone="green" icon={<CheckCircle2 className="h-4 w-4" />} title="Vendas realizadas" value={String(sales.length)}
          text={sales.length ? `${listPt([...salesBySeller].map(([id, n]) => `${n} de ${nameOf(id)}`))} · ${listPt([...new Set(sales.map((s) => fmtDay(s.day)))].slice(0, 6))}` : "Nenhuma venda registrada no período."} />
        <Kpi tone="amber" icon={<Zap className="h-4 w-4" />} title="Maior gargalo" value={worst ? f1(worst.p) : "—"} text={worst ? `${worst.m.name}: ${n0(worst.done)} de ${n0(worst.goal)} da meta do time.` : "Sem metas cadastradas."} />
        <Kpi tone="red" icon={<Target className="h-4 w-4" />} title="Melhor indicador" value={bestM ? f1(bestM.p) : "—"} text={bestM ? `${bestM.m.name}: ${n0(bestM.done)} de ${n0(bestM.goal)}.` : "—"} />
        <Kpi tone="dark" icon={<AlertTriangle className="h-4 w-4" />} title="Dias sem registro" value={`${gapDays.length}/${workdays.filter((x) => x < today).length}`} text={streak >= 2 ? `Maior apagão: ${streak} dias úteis seguidos a partir de ${fmtDay(bestFrom)}.` : "Sem apagões longos no período."} />
      </section>

      <section className="rp-card flex gap-4 rounded-2xl border-l-4 border-red-500 bg-slate-900 p-6 text-slate-100">
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-red-500/20 text-red-400"><Star className="h-5 w-5" /></span>
        <div><h2 className="font-bold text-white">Resumo executivo direto para a diretoria</h2><p className="mt-2 leading-relaxed text-slate-300">{resumo}</p></div>
      </section>

      {/* Funil */}
      <Section kicker="Diagnóstico visual" title="Gargalos da empresa" sub="Onde o esforço está travando e onde o dinheiro está vazando.">
        <div className="rp-card rounded-2xl border border-slate-200 bg-white p-5">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
            <h3 className="font-bold">A. Funil comercial</h3>
            <div className="flex gap-1 rounded-lg bg-slate-100 p-1 text-xs print:hidden">
              {[{ id: "team", n: "Equipe total" }, ...people.map((s) => ({ id: s.id, n: s.name }))].map((o) => (
                <button key={o.id} onClick={() => setView(o.id)} className={cn("rounded-md px-2.5 py-1 font-semibold", view === o.id ? "bg-slate-900 text-white" : "text-slate-600")}>{o.n}</button>
              ))}
            </div>
          </div>
          <div className="space-y-2.5">
            {funnel.map((m, i) => {
              const p = parentOf(m); const v = val(m); const g = gl(m);
              const c = p ? conv(v, val(p)) : null; const pp = g ? pct(v, g) : null;
              const w = Math.min(100, p ? (c ?? 0) : (pp ?? 0));
              const color = (p ? c ?? 0 : pp ?? 0) >= 60 ? "bg-emerald-500" : (p ? c ?? 0 : pp ?? 0) >= 25 ? "bg-amber-500" : "bg-red-500";
              return (
                <div key={m.id} className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2.5">
                  <div className="flex items-center justify-between gap-2 text-sm">
                    <span className="flex items-center gap-2 font-semibold"><span className="flex h-5 w-5 items-center justify-center rounded bg-slate-900 text-[10px] text-white">{i + 1}</span>{p ? `↳ ${m.name}` : m.name}</span>
                    <span className="font-bold">{p ? `${n0(v)} de ${n0(val(p))}` : g ? `${n0(v)} / ${n0(g)}` : n0(v)} <span className="font-normal text-slate-500">({p ? f1(c) : g ? f1(pp) : "sem meta"})</span></span>
                  </div>
                  <div className="mt-2 h-2 overflow-hidden rounded-full bg-slate-200"><div className={cn("h-full rounded-full", color)} style={{ width: `${w}%` }} /></div>
                </div>
              );
            })}
          </div>
        </div>

        <div className="rp-card rounded-2xl border border-slate-200 bg-white p-5">
          <h3 className="font-bold">B. Linha do tempo do período</h3>
          <p className="mb-3 text-sm text-slate-500">Verde = venda · azul = atividade registrada · vermelho = dia útil sem nenhum lançamento.</p>
          <div className="grid grid-cols-5 gap-2 sm:grid-cols-10">
            {days.map((x) => {
              const sale = saleDay.has(x), act = activeDay.has(x), we = isWeekend(x), fut = x > today;
              return (
                <div key={x} className={cn("rounded-lg border px-1 py-1.5 text-center text-[11px]",
                  sale ? "border-emerald-600 bg-emerald-600 text-white" : act ? "border-sky-200 bg-sky-50 text-sky-700" : fut || we ? "border-slate-200 bg-white text-slate-400" : "border-red-200 bg-red-50 text-red-600")}>
                  <b className="block text-xs">{fmtDay(x)}</b>{sale ? "★ venda" : act ? "ativo" : fut ? "—" : we ? "fds" : "0 reg."}
                </div>
              );
            })}
          </div>
          {sales.length > 0 && (
            <div className="mt-4 rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-sm">
              <p className="mb-1 text-xs font-bold uppercase text-emerald-700">Vendas do período</p>
              {sales.slice().sort((a, b) => a.day.localeCompare(b.day)).map((s, i) => <p key={s.id}><b>{fmtDay(s.day)}:</b> Venda #{i + 1} — {s.channel || "sem canal"} · <i>{nameOf(s.seller_id)}</i></p>)}
            </div>
          )}
        </div>

        {gargalos.length > 0 && (
          <div>
            <h3 className="mb-3 font-bold">C. Gargalos mapeados (gravidade e impacto)</h3>
            <div className="grid gap-4 md:grid-cols-3">
              {gargalos.map((g, i) => (
                <div key={i} className="rp-card rounded-2xl border border-slate-200 bg-white p-4">
                  <div className="flex items-center justify-between text-xs"><span className="text-slate-400">#{String(i + 1).padStart(2, "0")}</span><span className={cn("rounded-full px-2 py-0.5 font-bold", g.sev === "CRÍTICO" ? "bg-red-50 text-red-600" : "bg-amber-50 text-amber-700")}>{g.sev}</span></div>
                  <p className="mt-2 font-bold">{g.title}</p><p className="mt-1 text-sm text-slate-600">{g.text}</p>
                  <div className="mt-3 flex justify-between text-xs font-semibold"><span>{g.tag}</span><span className={g.sev === "CRÍTICO" ? "text-red-600" : "text-amber-600"}>{Math.min(100, g.impact)}%</span></div>
                  <div className="mt-1 h-1.5 rounded-full bg-slate-100"><div className={cn("h-full rounded-full", g.sev === "CRÍTICO" ? "bg-red-500" : "bg-amber-500")} style={{ width: `${Math.min(100, g.impact)}%` }} /></div>
                </div>
              ))}
            </div>
          </div>
        )}
      </Section>

      {/* Pontos positivos */}
      <Section kicker="Base validada para escalar" title="O que foi feito (pontos positivos)">
        <div className="grid gap-4 md:grid-cols-3">
          <Pos title="Prova de que o funil converte" text={goodConv.length ? "Quando executado, o processo entrega boas taxas:" : "Ainda sem conversões acima de 30% registradas."}>
            {goodConv.slice(0, 4).map((r) => <Row key={r.m.id} a={r.m.name} b={f1(r.c)} />)}
          </Pos>
          <Pos title="Canais das vendas" text={sales.length ? `As vendas vieram de ${channels.length} fonte${channels.length > 1 ? "s" : ""}:` : "Nenhuma venda registrada no período."}>
            {channels.map((c) => <Row key={c} a={c} b={`${sales.filter((s) => (s.channel || "Sem canal") === c).length} venda(s)`} />)}
          </Pos>
          <Pos title="Quem puxou cada indicador" text={bestM ? `${bestM.m.name} teve a maior aderência da equipe (${f1(bestM.p)} da meta).` : ""}>
            {leaders.slice(0, 5).map((l) => <Row key={l.m.id} a={`${l.m.name}`} b={`${l.s.name}: ${n0(l.v)}`} />)}
          </Pos>
        </div>
      </Section>

      {/* Tabela */}
      <Section kicker="Raio-x completo do período" title={`Painel completo de métricas — ${listPt(people.map((s) => s.name))}`} sub={`Todos os ${ms.length} indicadores acompanhados no checklist.`}>
        <div className="rp-card overflow-x-auto rounded-2xl border border-slate-200 bg-white">
          <table className="w-full text-sm">
            <thead className="bg-slate-900 text-left text-xs uppercase text-white">
              <tr><th className="px-4 py-3">Indicador</th><th className="px-3 py-3 text-right">Meta/vend.</th>{people.map((s) => <th key={s.id} className="px-3 py-3 text-right">{s.name}</th>)}<th className="px-3 py-3 text-right">Total equipe</th><th className="px-4 py-3">Desempenho</th></tr>
            </thead>
            <tbody>
              {ms.map((m) => {
                const p = parentOf(m); const t = team(m); const g = teamGoal(m);
                const perf = p ? conv(t, team(p)) : pct(t, g); const first = people.find((s) => goalOf(m, s));
                return (
                  <tr key={m.id} className="border-t border-slate-100">
                    <td className="px-4 py-2.5 font-medium">{p ? `↳ ${m.name}` : m.name}</td>
                    <td className="px-3 py-2.5 text-right text-slate-500">{first ? n0(goalOf(m, first)!) : "—"}</td>
                    {people.map((s) => { const v = get(s.id, m.id); const g2 = goalOf(m, s); const pp = p ? conv(v, get(s.id, p.id)) : pct(v, g2);
                      return <td key={s.id} className={cn("px-3 py-2.5 text-right", v === 0 && (g2 || p) ? "font-semibold text-red-600" : "")}>{n0(v)}{pp !== null && ` (${f1(pp)})`}</td>; })}
                    <td className="px-3 py-2.5 text-right font-bold">{p ? `${n0(t)} de ${n0(team(p))}` : g ? `${n0(t)} / ${n0(g)}` : n0(t)}</td>
                    <td className="px-4 py-2.5"><span className={cn("text-xs font-semibold", (perf ?? 0) >= 30 ? "text-emerald-700" : "text-red-600")}>{perf === null ? "—" : `${f1(perf)}${p ? " (conv.)" : ""}`}</span>
                      {perf !== null && <div className="mt-1 h-1.5 w-28 rounded-full bg-slate-100"><div className={cn("h-full rounded-full", perf >= 60 ? "bg-emerald-500" : perf >= 25 ? "bg-amber-500" : "bg-red-500")} style={{ width: `${Math.min(100, perf)}%` }} /></div>}</td>
                  </tr>
                );
              })}
              <tr className="border-t border-slate-100 bg-slate-50"><td className="px-4 py-2.5 font-medium">Vendas registradas</td><td className="px-3 text-right">—</td>{people.map((s) => <td key={s.id} className="px-3 text-right">{salesBySeller.get(s.id) ?? 0}</td>)}<td className="px-3 text-right font-bold">{sales.length}</td><td /></tr>
              <tr className="border-t border-slate-100 bg-slate-50"><td className="px-4 py-2.5 font-medium">Dias preenchidos</td><td className="px-3 text-right">—</td>{people.map((s) => <td key={s.id} className="px-3 text-right">{filled(s)}/{elapsed}</td>)}<td className="px-3 text-right font-bold">{regDays}/{elapsed}</td><td /></tr>
            </tbody>
          </table>
        </div>
      </Section>

      {/* Plano de ação */}
      <Section kicker="Próximo período" title="Plano de ação prático" sub="Use as caixas na reunião de alinhamento com a equipe.">
        <div className="rp-card rounded-2xl border border-orange-200 bg-white p-5">
          <p className="mb-3 flex items-center gap-2 font-bold"><span className="rounded-md bg-orange-600 px-2 py-0.5 text-xs text-white">SEMANA 1 · URGENTE</span> Ações imediatas</p>
          <div className="space-y-2">
            {gargalos.slice(0, 3).map((g, i) => <Check key={i} b={`${i + 1}. ${g.title}:`} t={acaoPara(g.title)} />)}
            {!gargalos.length && <Check b="1. Manter o ritmo:" t="nenhum gargalo grave no período — subir a meta de forma gradual." />}
          </div>
        </div>
        <div className="grid gap-4 md:grid-cols-2">
          {people.map((s) => {
            const piores = tops.filter((m) => goalOf(m, s)).map((m) => ({ m, p: pct(get(s.id, m.id), goalOf(m, s)) ?? 0 })).sort((a, b) => a.p - b.p).slice(0, 3);
            return (
              <div key={s.id} className="rp-card rounded-2xl border border-slate-200 bg-white p-5">
                <p className="text-[11px] font-bold uppercase text-red-600">Foco individual</p><p className="mb-3 text-lg font-bold">{s.name}</p>
                <div className="space-y-2">{piores.map((x) => <Check key={x.m.id} b={`Subir ${x.m.name.toLowerCase()}:`} t={`fez ${n0(get(s.id, x.m.id))} de ${n0(goalOf(x.m, s)!)} (${f1(x.p)}). Meta diária de ${n0(goalFor(base.goals, x.m, s.id).daily ?? 0)}.`} />)}
                  {filled(s) < elapsed && <Check b="Preencher todo dia:" t={`preencheu ${filled(s)} de ${elapsed} dias úteis.`} />}</div>
              </div>
            );
          })}
        </div>
        <div className="grid gap-4 md:grid-cols-3">
          <Pillar tag="PILAR 1 · FIM DO DIA" color="bg-red-600" title="Trava diária de preenchimento" text="Checklist e bloco de notas preenchidos todo fim de expediente, com conferência rápida do gestor. Fim dos apagões." />
          <Pillar tag="PILAR 2 · 09H ÀS 10H" color="bg-orange-500" title="Hora fixa de prospecção" text="1 hora fixa toda manhã só para ligações, follow-ups e lista de troca, antes de apagar incêndios do dia." />
          <Pillar tag="PILAR 3 · ESCALA" color="bg-emerald-600" title="Meta em rampa" text="Garantir 50% da meta na semana 1 e escalar para 80–100% nas semanas 2 e 3, com check-in semanal." />
        </div>
      </Section>
      <p className="pb-6 text-center text-xs text-slate-400">{name} · Relatório de desempenho comercial · {label}</p>
    </>
  );
}

function acaoPara(t: string): string {
  const s = t.toLowerCase();
  if (s.includes("apagão")) return "preenchimento obrigatório do checklist até o fim do expediente, com conferência diária do gestor.";
  if (s.includes("travado")) return "repescar cada cliente que parou nessa etapa, entender a trava e montar proposta de fechamento.";
  if (s.includes("zerado")) return "conversa individual e meta mínima diária nos indicadores zerados, acompanhada no relatório do dia.";
  if (s.includes("bloco de notas")) return "registrar no bloco de notas objeções, valores e motivos de cada atendimento.";
  return "bloco fixo diário dedicado a esse indicador até voltar ao ritmo da meta.";
}

function Section({ kicker, title, sub, children }: { kicker: string; title: string; sub?: string; children: React.ReactNode }) {
  return <section className="space-y-4"><div><p className="text-[11px] font-bold uppercase tracking-wider text-red-600">{kicker}</p><h2 className="text-2xl font-extrabold tracking-tight">{title}</h2>{sub && <p className="text-sm text-slate-500">{sub}</p>}</div>{children}</section>;
}
function Kpi({ tone, icon, title, value, text }: { tone: "green" | "amber" | "red" | "dark"; icon: React.ReactNode; title: string; value: string; text: string }) {
  const t = { green: "border-slate-200 bg-white text-emerald-600", amber: "border-amber-200 bg-amber-50/40 text-amber-600", red: "border-red-200 bg-white text-red-600", dark: "border-slate-900 bg-slate-900 text-red-400" }[tone];
  return (
    <div className={cn("rp-card rounded-2xl border p-4", t)}>
      <div className="flex items-center justify-between"><p className={cn("text-xs font-bold uppercase", tone === "dark" ? "text-slate-300" : "text-slate-500")}>{title}</p>{icon}</div>
      <p className="mt-2 text-3xl font-extrabold">{value}</p>
      <p className={cn("mt-1 text-xs", tone === "dark" ? "text-slate-300" : "text-slate-600")}>{text}</p>
    </div>
  );
}
function Pos({ title, text, children }: { title: string; text: string; children: React.ReactNode }) {
  return <div className="rp-card rounded-2xl border border-emerald-200 bg-white p-5"><p className="font-bold">{title}</p><p className="mt-1 text-sm text-slate-600">{text}</p><div className="mt-3 space-y-1.5">{children}</div></div>;
}
function Row({ a, b }: { a: string; b: string }) {
  return <div className="flex justify-between gap-2 rounded-md bg-emerald-50 px-3 py-1.5 text-xs font-medium text-emerald-800"><span>{a}</span><span>{b}</span></div>;
}
function Check({ b, t }: { b: string; t: string }) {
  return <label className="flex gap-2.5 rounded-lg border border-orange-100 bg-orange-50/40 p-3 text-sm"><input type="checkbox" className="mt-0.5" /><span><b>{b}</b> {t}</span></label>;
}
function Pillar({ tag, color, title, text }: { tag: string; color: string; title: string; text: string }) {
  return <div className="rp-card rounded-2xl bg-slate-900 p-5 text-white"><span className={cn("rounded px-2 py-0.5 text-[10px] font-bold", color)}>{tag}</span><p className="mt-3 font-bold">{title}</p><p className="mt-1 text-sm text-slate-300">{text}</p></div>;
}
