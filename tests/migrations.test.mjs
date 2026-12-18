// Sequência e integridade das migrations.
// 1) Monta um banco NOVO e vazio com TODAS as migrations do repositório, em ordem, inclusive as
//    @supabase-only (com cron, net, vault e storage simulados). Nenhum dado real, nenhuma credencial.
// 2) Compara o esquema resultante com a impressão digital da produção (supabase/esquema-producao.json,
//    tirada só com leitura). As exceções aceitas estão documentadas no próprio arquivo.
import { readFileSync, existsSync } from "node:fs";
import { listarMigrations, montarBanco } from "./lib/montar-banco.mjs";

const RAIZ = new URL("..", import.meta.url).pathname;
const MIG = process.argv[2] ?? `${RAIZ}supabase/migrations`;
const esperado = JSON.parse(readFileSync(`${RAIZ}supabase/esquema-producao.json`, "utf8"));
const IMPRESSAO = readFileSync(`${RAIZ}scripts/esquema/impressao-digital.sql`, "utf8").replace(
  /select tipo, nome, left\(h, 12\) h from obj order by tipo, nome;\s*$/,
  "select tipo, count(*)::int n, left(md5(string_agg(nome||':'||left(h,12), ',' order by nome)), 10) g from obj group by tipo order by tipo;",
);

let pass = 0, failN = 0;
const ok = (name, cond, extra = "") => {
  if (cond) { pass++; console.log("  ✓", name); }
  else { failN++; console.log("  ✗", name, extra); }
};

console.log("# Sequência dos arquivos");
const arquivos = listarMigrations(MIG);
const versoes = arquivos.map((f) => f.split("_")[0]);
ok("todo arquivo começa com versão de 14 dígitos e tem nome", arquivos.every((f) => /^\d{14}_[a-z0-9_]+\.sql$/.test(f)), arquivos.filter((f) => !/^\d{14}_[a-z0-9_]+\.sql$/.test(f)).join(", "));
ok("nenhuma versão repetida", new Set(versoes).size === versoes.length);
ok("nenhum nome repetido", new Set(arquivos.map((f) => f.slice(15))).size === arquivos.length);

console.log("# Montagem do zero, em ordem");
let db, aplicadas = [];
try {
  ({ db, aplicadas } = await montarBanco(MIG));
  ok(`as ${arquivos.length} migrations rodam em ordem num banco vazio`, aplicadas.length === arquivos.length);
} catch (e) {
  ok("as migrations rodam em ordem num banco vazio", false, e.message);
  console.log(`\n${pass} passaram, ${failN} falharam`);
  process.exit(1);
}
ok("aplicadas exatamente na ordem alfabética dos arquivos", aplicadas.join() === arquivos.join());

console.log("# Esquema igual ao da produção (impressão digital, só estrutura)");
const atual = Object.fromEntries((await db.query(IMPRESSAO)).rows.map((r) => [r.tipo, { n: Number(r.n), g: r.g }]));
const excIndice = esperado.excecoes.find((x) => x.tipo === "indice");
const excPr1 = esperado.excecoes.find((x) => x.arquivo);
const pr1Presente = existsSync(`${MIG}/${excPr1.arquivo}`);
for (const [tipo, prod] of Object.entries(esperado.tipos)) {
  let alvo = prod, nota = "";
  if (tipo === excIndice.tipo) { alvo = excIndice.producao_sem_o_objeto; nota = ` (sem ${excIndice.objeto}: decisão pendente)`; }
  if (!pr1Presente && excPr1.esperado_sem_o_arquivo[tipo]) { alvo = excPr1.esperado_sem_o_arquivo[tipo]; nota = " (sem ops_seguranca: chega com o PR #1)"; }
  const a = atual[tipo];
  ok(`${tipo}: ${alvo.n} objetos iguais à produção${nota}`, a && a.n === alvo.n && a.g === alvo.g, `(banco montado: ${a ? `${a.n}:${a.g}` : "nenhum"}, esperado ${alvo.n}:${alvo.g})`);
}
ok("nenhum tipo de objeto a mais que a produção", Object.keys(atual).every((t) => t in esperado.tipos), Object.keys(atual).filter((t) => !(t in esperado.tipos)).join(", "));

console.log("# Integridade");
const versao = (await db.query("show server_version")).rows[0].server_version;
console.log(`  (banco de teste: PostgreSQL ${versao}; produção: ${esperado.postgres_producao})`);
const semRls = (await db.query("select count(*)::int n from pg_class c join pg_namespace n on n.oid=c.relnamespace where n.nspname='public' and c.relkind='r' and not c.relrowsecurity")).rows[0].n;
ok("toda tabela em public tem RLS ligado", semRls === 0, `(${semRls} sem RLS)`);
const invalidas = (await db.query("select count(*)::int n from pg_index where not indisvalid")).rows[0].n;
ok("nenhum índice inválido", invalidas === 0);
const semSearchPath = (await db.query(`select string_agg(n.nspname||'.'||p.proname, ', ') v from pg_proc p join pg_namespace n on n.oid=p.pronamespace
  where n.nspname in ('public','private') and p.prosecdef and not exists (select 1 from unnest(coalesce(p.proconfig, '{}')) c where c like 'search_path=%')`)).rows[0].v;
ok("toda função SECURITY DEFINER fixa o search_path", !semSearchPath, semSearchPath ?? "");

console.log(`\n${pass} passaram, ${failN} falharam`);
process.exit(failN ? 1 : 0);
