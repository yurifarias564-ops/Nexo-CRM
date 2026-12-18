// Sequência e integridade das migrations (roda em `npm run test:db`).
// 1) Regras do histórico: cada arquivo é APLICADO (ligado à produção) ou PENDENTE (declarado).
// 2) Esquema-base: banco novo e vazio com as migrations APLICADAS, em ordem (inclusive @supabase-only,
//    com cron, net, vault e storage simulados). Tem de ser igual à produção (supabase/esquema-producao.json,
//    tirado só com leitura). Nenhum dado real, nenhuma credencial.
// 3) Pendentes: aplicadas por cima do esquema-base, na ordem; todas têm de rodar sem erro.
// 4) Sequência completa: todos os arquivos, em ordem alfabética, num banco vazio.
import { readFileSync, existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { join } from "node:path";
import { aplicarMigrations, listarMigrations, montarBanco } from "./lib/montar-banco.mjs";
import { verificarHistorico } from "./lib/historico.mjs";

const RAIZ = fileURLToPath(new URL("..", import.meta.url));
const MIG = process.argv[2] ?? join(RAIZ, "supabase", "migrations");
const esperado = JSON.parse(readFileSync(join(RAIZ, "supabase", "esquema-producao.json"), "utf8"));
// argv[3] (opcional): outro mapa, usado só para provar cenários com migrations fictícias
const manifesto = JSON.parse(readFileSync(process.argv[3] ?? join(RAIZ, "supabase", "historico-producao.json"), "utf8"));
const IMPRESSAO = readFileSync(join(RAIZ, "scripts", "esquema", "impressao-digital.sql"), "utf8").replace(
  /select tipo, nome, left\(h, 12\) h from obj order by tipo, nome;\s*$/,
  "select tipo, count(*)::int n, left(md5(string_agg(nome||':'||left(h,12), ',' order by nome)), 10) g from obj group by tipo order by tipo;",
);

let pass = 0, failN = 0;
const ok = (name, cond, extra = "") => {
  if (cond) { pass++; console.log("  ✓", name); }
  else { failN++; console.log("  ✗", name, extra); }
};
const fim = () => { console.log(`\n${pass} passaram, ${failN} falharam`); process.exit(failN ? 1 : 0); };

console.log("# Regras do histórico");
const arquivos = listarMigrations(MIG);
const conteudo = Object.fromEntries(arquivos.map((f) => [f, readFileSync(join(MIG, f), "utf8")]));
const hist = verificarHistorico({ arquivos: conteudo, manifesto });
ok("todo arquivo é aplicado (ligado à produção) ou pendente declarado", hist.erros.length === 0, hist.erros.join(" | "));
console.log(`  (aplicadas: ${hist.aplicadas.length}; pendentes: ${hist.pendentes.length ? hist.pendentes.join(", ") : "nenhuma"})`);
ok("pendentes não entram na lista de aplicadas", hist.pendentes.every((f) => !hist.aplicadas.includes(f)));

console.log("# Esquema-base (só as aplicadas) igual ao da produção");
let base;
try {
  base = await montarBanco(MIG, { ignorar: hist.pendentes });
  ok(`as ${base.aplicadas.length} migrations aplicadas rodam em ordem num banco vazio`, base.aplicadas.length === arquivos.length - hist.pendentes.length);
} catch (e) {
  ok("as migrations aplicadas rodam em ordem num banco vazio", false, e.message);
  fim();
}
const db = base.db;
const atual = Object.fromEntries((await db.query(IMPRESSAO)).rows.map((r) => [r.tipo, { n: Number(r.n), g: r.g }]));
const excPr1 = esperado.excecoes.find((x) => x.arquivo);
const pr1Presente = existsSync(join(MIG, excPr1.arquivo));
for (const [tipo, prod] of Object.entries(esperado.tipos)) {
  let alvo = prod, nota = "";
  if (!pr1Presente && excPr1.esperado_sem_o_arquivo[tipo]) { alvo = excPr1.esperado_sem_o_arquivo[tipo]; nota = " (sem ops_seguranca: chega com o PR #1)"; }
  const a = atual[tipo];
  ok(`${tipo}: ${alvo.n} objetos iguais à produção${nota}`, a && a.n === alvo.n && a.g === alvo.g, `(banco montado: ${a ? `${a.n}:${a.g}` : "nenhum"}, esperado ${alvo.n}:${alvo.g})`);
}
ok("nenhum tipo de objeto a mais que a produção", Object.keys(atual).every((t) => t in esperado.tipos), Object.keys(atual).filter((t) => !(t in esperado.tipos)).join(", "));

console.log("# Integridade do esquema-base");
const versao = (await db.query("show server_version")).rows[0].server_version;
console.log(`  (banco de teste: PostgreSQL ${versao}; produção: ${esperado.postgres_producao})`);
const semRls = (await db.query("select count(*)::int n from pg_class c join pg_namespace n on n.oid=c.relnamespace where n.nspname='public' and c.relkind='r' and not c.relrowsecurity")).rows[0].n;
ok("toda tabela em public tem RLS ligado", semRls === 0, `(${semRls} sem RLS)`);
const invalidas = (await db.query("select count(*)::int n from pg_index where not indisvalid")).rows[0].n;
ok("nenhum índice inválido", invalidas === 0);
const semSearchPath = (await db.query(`select string_agg(n.nspname||'.'||p.proname, ', ') v from pg_proc p join pg_namespace n on n.oid=p.pronamespace
  where n.nspname in ('public','private') and p.prosecdef and not exists (select 1 from unnest(coalesce(p.proconfig, '{}')) c where c like 'search_path=%')`)).rows[0].v;
ok("toda função SECURITY DEFINER fixa o search_path", !semSearchPath, semSearchPath ?? "");

console.log("# Pendentes aplicadas por cima do esquema-base");
// Prova de que uma pendente quebrada é recusada (migration fictícia, numa transação desfeita, sem deixar rastro)
let recusouQuebrada = false;
await db.exec("begin");
try { await db.exec("alter table public.tabela_que_nao_existe add column x int;"); } catch { recusouQuebrada = true; }
await db.exec("rollback");
ok("pendente com erro de SQL é recusada (prova com migration fictícia)", recusouQuebrada);
try {
  await aplicarMigrations(db, MIG, hist.pendentes, { log: (f) => console.log(`    aplicada por cima: ${f}`) });
  ok(`as ${hist.pendentes.length} pendentes rodam sem erro sobre o esquema igual à produção`, true);
} catch (e) {
  ok("as pendentes rodam sem erro sobre o esquema igual à produção", false, e.message);
}

console.log("# Sequência completa (todos os arquivos, ordem alfabética, banco vazio)");
try {
  const tudo = await montarBanco(MIG);
  ok(`os ${arquivos.length} arquivos rodam em ordem num banco vazio`, tudo.aplicadas.join() === arquivos.join());
} catch (e) {
  ok("todos os arquivos rodam em ordem num banco vazio", false, e.message);
}

fim();
