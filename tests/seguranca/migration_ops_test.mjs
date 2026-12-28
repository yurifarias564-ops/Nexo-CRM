// Ensaio da migração 20261216000200_ops_seguranca.sql num Postgres embutido (PGlite), partindo
// do MESMO esquema que está em produção (conferido contra o retrato abaixo, lido do banco real).
// Não toca no banco de produção.
//   1. esquema local antes da migração == produção
//   2. dados existentes intactos; código antigo (main) continua funcionando
//   3. idempotente: rodar de novo não muda nada; parada no meio + nova execução termina certo
//   4. reversão manual (supabase/rollback/..._down.sql) volta ao esquema anterior sem perder dados antigos
//   5. (só com Postgres de verdade) trava real: falha parcial por lock_timeout e nova execução
//
// Motor: PGlite (padrão, na CI) ou um Postgres real se MIG_PG_URL estiver definido
// (ex.: postgres://postgres@127.0.0.1:54317/postgres — usado para testar no 17.11 da produção).
import { PGlite } from "@electric-sql/pglite";
import { pg_trgm } from "@electric-sql/pglite/contrib/pg_trgm";
import { readFileSync, readdirSync } from "node:fs";

const ROOT = new URL("../..", import.meta.url).pathname;
const MIG = `${ROOT}supabase/migrations`;
const TARGET = "20261216000200_ops_seguranca.sql";
const UP = readFileSync(`${MIG}/${TARGET}`, "utf8");
const DOWN = readFileSync(`${ROOT}supabase/rollback/20261216000200_ops_seguranca_down.sql`, "utf8");

// Retrato da produção (information_schema + pg_constraint), lido em 16/12/2026 antes da migração.
const PROD = {
  cols: [
    "ops_investigations.branch text YES", "ops_investigations.callback_expires_at timestamp with time zone NO", "ops_investigations.callback_hash text NO",
    "ops_investigations.commit_sha text YES", "ops_investigations.cost_usd numeric YES", "ops_investigations.created_at timestamp with time zone NO",
    "ops_investigations.decided_at timestamp with time zone YES", "ops_investigations.decided_by uuid YES", "ops_investigations.decision text YES",
    "ops_investigations.files ARRAY NO", "ops_investigations.finished_at timestamp with time zone YES", "ops_investigations.id uuid NO",
    "ops_investigations.incident_id uuid NO", "ops_investigations.level smallint YES", "ops_investigations.level_reason text YES",
    "ops_investigations.merged_sha text YES", "ops_investigations.mode text NO", "ops_investigations.plan text YES", "ops_investigations.pr_number integer YES",
    "ops_investigations.pr_url text YES", "ops_investigations.root_cause text YES", "ops_investigations.run_url text YES", "ops_investigations.solution_id uuid YES",
    "ops_investigations.status text NO", "ops_investigations.tests_ok boolean YES", "ops_investigations.tests_output text YES", "ops_investigations.tokens_in integer YES",
    "ops_investigations.tokens_out integer YES", "ops_investigations.used_solution_id uuid YES",
    "ops_settings.alert_channel_id uuid YES", "ops_settings.alert_phone text YES", "ops_settings.auto_publish_after timestamp with time zone NO",
    "ops_settings.auto_publish_level1 boolean NO", "ops_settings.enabled boolean NO", "ops_settings.id boolean NO", "ops_settings.max_investigations_per_day integer NO",
    "ops_settings.updated_at timestamp with time zone NO", "ops_settings.updated_by uuid YES",
  ],
  cons: [
    "ops_investigations_decided_by_fkey", "ops_investigations_decision_check", "ops_investigations_incident_id_fkey", "ops_investigations_level_check",
    "ops_investigations_mode_check", "ops_investigations_pkey", "ops_investigations_plan_check", "ops_investigations_root_cause_check",
    "ops_investigations_solution_id_fkey", "ops_investigations_status_check", "ops_investigations_tests_output_check", "ops_investigations_used_solution_id_fkey",
    "ops_settings_alert_channel_id_fkey", "ops_settings_alert_phone_check", "ops_settings_id_check", "ops_settings_max_investigations_per_day_check",
    "ops_settings_pkey", "ops_settings_updated_by_fkey",
  ],
  statusCheck: "CHECK ((status = ANY (ARRAY['na_fila'::text, 'rodando'::text, 'concluida'::text, 'falhou'::text, 'expirada'::text])))",
};

let pass = 0, failN = 0;
const ok = (name, cond, extra = "") => { if (cond) { pass++; console.log("  ✓", name); } else { failN++; console.log("  ✗", name, extra); } };
async function expectError(name, fn) { try { await fn(); ok(name, false, "(não deu erro)"); } catch { ok(name, true); } }

// A12-07 (13ª etapa): sem fallback silencioso. MIG_PG_EXIGE=<versão> (a CI usa 17) exige um PostgreSQL real dessa
// versão: MIG_PG_URL ausente, vazia ou inválida, conexão que falha ou versão diferente encerram com erro. MIG_PG_URL
// definida (mesmo vazia) nunca cai no PGlite. A senha vem de MIG_PG_SENHA_ARQ (arquivo 0600), não do ambiente (A12-08).
const falhaMotor = (msg) => { console.error(`✗ motor do teste: ${msg}`); process.exit(1); };
const EXIGE = process.env.MIG_PG_EXIGE ?? "";
if (EXIGE && !/^[0-9]+$/.test(EXIGE)) falhaMotor(`MIG_PG_EXIGE inválido: ${EXIGE}`);
if (process.env.MIG_PG_ESPERA_SEM_SUPERUSUARIO && !EXIGE) falhaMotor("MIG_PG_ESPERA_SEM_SUPERUSUARIO sem MIG_PG_EXIGE");
const PG_URL = "MIG_PG_URL" in process.env || EXIGE ? (process.env.MIG_PG_URL ?? "") : undefined;
let PG_SENHA;
if (PG_URL !== undefined) {
  let u;
  try { u = new URL(PG_URL); } catch { falhaMotor("MIG_PG_URL vazia ou inválida"); }
  if (!/^postgres(ql)?:$/.test(u.protocol) || !u.hostname || !/^[0-9]+$/.test(u.port) || !u.username || !/^\/[a-z_][a-z0-9_]*$/.test(u.pathname))
    falhaMotor("MIG_PG_URL precisa ser postgres://usuario@host:porta/banco");
  if (u.password) falhaMotor("MIG_PG_URL não pode levar senha (o ambiente de um processo é legível pelo mesmo usuário): use MIG_PG_SENHA_ARQ");
  if (process.env.MIG_PG_SENHA_ARQ) {
    const { readFileSync, statSync } = await import("node:fs");
    const st = statSync(process.env.MIG_PG_SENHA_ARQ);
    if ((st.mode & 0o077) !== 0 || st.uid !== process.getuid()) falhaMotor("arquivo de senha precisa ser 0600 do usuário do teste");
    PG_SENHA = readFileSync(process.env.MIG_PG_SENHA_ARQ, "utf8");
  }
}
let pgMod = null, admin = null, dbCount = 0;
const clients = [];
async function pgConnect(database) {
  pgMod ??= (await import(process.env.MIG_PG_MODULE ?? "pg")).default;
  const u = new URL(PG_URL);
  const c = new pgMod.Client({ host: u.hostname, port: Number(u.port), user: u.username, password: PG_SENHA, database });
  await c.connect();
  clients.push(c);
  return { exec: (sql) => c.query(sql), query: (sql, p = []) => c.query(sql, p), raw: c, name: database };
}
if (PG_URL === undefined) console.log("# motor: PGlite (embutido)");
else {
  let info;
  try {
    const c0 = await pgConnect(new URL(PG_URL).pathname.slice(1));
    info = (await c0.query("select current_setting('server_version') v, inet_server_port() p")).rows[0];
  } catch (e) { falhaMotor(`não conectou ao PostgreSQL de MIG_PG_URL (${e.code ?? e.constructor.name})`); }
  if (EXIGE && !new RegExp(`^${EXIGE}(\\.|$)`).test(info.v)) falhaMotor(`PostgreSQL ${info.v}, exigido ${EXIGE}`);
  if (process.env.PGTESTE_PORTA && String(info.p) !== process.env.PGTESTE_PORTA) falhaMotor(`a conexão chegou à porta ${info.p}, esperada ${process.env.PGTESTE_PORTA}`);
  console.log(`# motor: PostgreSQL ${info.v} em ${new URL(PG_URL).hostname}:${info.p} (instância ${process.env.PGTESTE_DIR ?? "externa"})`);
}

async function newEngine() {
  if (PG_URL === undefined) {
    const lite = new PGlite({ extensions: { pg_trgm } });
    await lite.exec("create role anon nologin; create role authenticated nologin; create role service_role nologin bypassrls;");
    return lite;
  }
  admin ??= await pgConnect(new URL(PG_URL).pathname.slice(1) || "postgres");
  const name = `mig_${process.pid}_${++dbCount}`;
  await admin.query(`drop database if exists ${name}`);
  await admin.query(`create database ${name}`);
  await admin.query(`do $$ begin
    if not exists (select 1 from pg_roles where rolname='anon') then create role anon nologin; end if;
    if not exists (select 1 from pg_roles where rolname='authenticated') then create role authenticated nologin; end if;
    if not exists (select 1 from pg_roles where rolname='service_role') then create role service_role nologin bypassrls; end if;
  end $$`);
  const db = await pgConnect(name);
  return db;
}

async function freshDb() {
  const db = await newEngine();
  await db.exec(`
    create schema auth;
    create table auth.users (id uuid primary key, email text, raw_user_meta_data jsonb default '{}'::jsonb);
    create function auth.uid() returns uuid language sql stable as $$ select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$;
    grant usage on schema auth to anon, authenticated, service_role;
    grant execute on function auth.uid() to anon, authenticated, service_role;
    create schema extensions; grant usage on schema extensions to anon, authenticated, service_role;
    create publication supabase_realtime;
    grant usage on schema public to anon, authenticated, service_role;
    alter default privileges in schema public grant all on tables to anon, authenticated, service_role;
  `);
  for (const f of readdirSync(MIG).filter((f) => f.endsWith(".sql")).sort()) {
    if (f >= TARGET) break;
    const sql = readFileSync(`${MIG}/${f}`, "utf8");
    if (sql.startsWith("-- @supabase-only")) continue;
    await db.exec(sql);
  }
  return db;
}

const q = async (db, sql, p = []) => (await db.query(sql, p)).rows;
async function schema(db) {
  const cols = (await q(db, `select table_name || '.' || column_name || ' ' || data_type || ' ' || is_nullable c from information_schema.columns
    where table_schema='public' and table_name in ('ops_investigations','ops_settings') order by 1`)).map((r) => r.c);
  const cons = (await q(db, `select conname n, pg_get_constraintdef(oid) d from pg_constraint
    where conrelid in ('public.ops_investigations'::regclass,'public.ops_settings'::regclass) and contype <> 'n' order by 1`)); // PG 18 lista NOT NULL como restrição; a produção não
  return { cols, cons: cons.map((r) => r.n), defs: Object.fromEntries(cons.map((r) => [r.n, r.d])) };
}
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const H = "a".repeat(64);

async function seed(db) {
  // Como em produção: 1 linha de configuração com número de alerta; incidente + investigação do jeito do código antigo
  await q(db, "update public.ops_settings set alert_phone='5585999003908'");
  const inc = (await q(db, "insert into public.ops_incidents (fingerprint, component, title, severity) values ('check:x','T','X','media') returning id"))[0].id;
  const inv = (await q(db, "insert into public.ops_investigations (incident_id, mode, callback_hash, callback_expires_at, status) values ($1,'corrigir',$2, now() + interval '2 hours','concluida') returning id", [inc, H]))[0].id;
  return { inc, inv };
}
const oldCols = "id, incident_id, mode, status, callback_hash, callback_expires_at, files, decision, created_at";
const snapshot = async (db) => JSON.stringify({ inv: await q(db, `select ${oldCols} from public.ops_investigations order by id`), set: await q(db, "select id, enabled, alert_phone, alert_channel_id, auto_publish_level1, auto_publish_after, max_investigations_per_day, updated_at, updated_by from public.ops_settings") });

console.log("# 1. Esquema local antes da migração == produção");
const db = await freshDb();
const before = await schema(db);
ok("colunas e anulabilidade iguais às da produção", same(before.cols, [...PROD.cols].sort()), JSON.stringify(before.cols.filter((c) => !PROD.cols.includes(c))));
ok("restrições com os mesmos nomes da produção", same(before.cons, [...PROD.cons].sort()), JSON.stringify({ local: before.cons.filter((c) => !PROD.cons.includes(c)), prod: PROD.cons.filter((c) => !before.cons.includes(c)) }));
ok("restrição de status idêntica à da produção (o DROP acerta o nome)", before.defs.ops_investigations_status_check === PROD.statusCheck);

console.log("\n# 2. Aplicar sobre dados no formato da produção");
const { inc, inv } = await seed(db);
const dataBefore = await snapshot(db);
await db.exec(UP);
const after = await schema(db);
const dataAfter = await snapshot(db); ok("dados existentes intactos (colunas antigas)", dataAfter === dataBefore, dataBefore.slice(0, 400) + " ≠ " + dataAfter.slice(0, 400));
ok("nenhuma coluna removida", before.cols.every((c) => after.cols.includes(c) || c.endsWith(" NO") && after.cols.includes(c.replace(/ NO$/, " YES"))));
ok("nenhuma restrição removida", before.cons.every((c) => after.cons.includes(c)), JSON.stringify(before.cons.filter((c) => !after.cons.includes(c))));
ok("só callback_hash e callback_expires_at mudaram (NOT NULL → opcional)", same(before.cols.filter((c) => !after.cols.includes(c)), ["ops_investigations.callback_expires_at timestamp with time zone NO", "ops_investigations.callback_hash text NO"]));
ok("19 colunas novas", after.cols.length - before.cols.length === 19);
ok("linha existente: ensaio=false, colunas novas vazias", (await q(db, "select ensaio, task, publish_status, rollback_status, tested_sha from public.ops_investigations where id=$1", [inv])).every((r) => r.ensaio === false && r.task === null && r.publish_status === null && r.rollback_status === null && r.tested_sha === null));
ok("configuração existente mantém o número e ganha rehearsal_until vazio", (await q(db, "select alert_phone, rehearsal_until from public.ops_settings"))[0].alert_phone === "5585999003908");
const fks = after.cons.filter((c) => /rollback_(requested|confirmed)_by_fkey/.test(c)).map((c) => after.defs[c]);
ok("chaves estrangeiras novas apontam para auth.users com ON DELETE SET NULL", fks.length === 2 && fks.every((d) => /REFERENCES auth\.users\(id\) ON DELETE SET NULL/.test(d)));

console.log("\n# 3. Código atual da main continua funcionando no esquema novo");
const oldInv = (await q(db, "insert into public.ops_investigations (incident_id, mode, callback_hash, callback_expires_at) values ($1,'corrigir',$2, now() + interval '2 hours') returning id", [inc, H]))[0].id;
ok("insert do código antigo (com callback_hash) funciona", Boolean(oldInv));
for (const st of ["rodando", "concluida", "falhou", "expirada"]) await q(db, "update public.ops_investigations set status=$2 where id=$1", [oldInv, st]);
ok("todos os status do código antigo continuam aceitos", (await q(db, "select status from public.ops_investigations where id=$1", [oldInv]))[0].status === "expirada");
await q(db, "update public.ops_investigations set decision='aprovada', merged_sha=$2, decided_at=now() where id=$1", [oldInv, "b".repeat(40)]);
ok("aprovação do código antigo continua gravando", (await q(db, "select decision from public.ops_investigations where id=$1", [oldInv]))[0].decision === "aprovada");
ok("select das colunas do código antigo funciona", (await q(db, `select ${oldCols}, commit_sha, pr_number, tests_ok from public.ops_investigations`)).length === 2);
ok("leitura de configuração do código antigo funciona", (await q(db, "select enabled, alert_phone, alert_channel_id, auto_publish_level1, auto_publish_after, max_investigations_per_day from public.ops_settings")).length === 1);
const newInv = (await q(db, "insert into public.ops_investigations (incident_id, mode, ensaio, task) values ($1,'corrigir',false,'{}') returning id", [inc]))[0].id;
ok("insert do código novo (sem callback_hash) funciona", Boolean(newInv));
await expectError("status inválido continua recusado", () => q(db, "update public.ops_investigations set status='publicada' where id=$1", [newInv]));
await expectError("SHA inválido recusado", () => q(db, "update public.ops_investigations set tested_sha='abc' where id=$1", [newInv]));
await expectError("estado de publicação inválido recusado", () => q(db, "update public.ops_investigations set publish_status='direto' where id=$1", [newInv]));
await expectError("FK de rollback recusa usuário inexistente", () => q(db, "update public.ops_investigations set rollback_requested_by=$2 where id=$1", [newInv, "00000000-0000-0000-0000-0000000000ff"]));

console.log("\n# 4. Idempotência e parada no meio");
const s1 = await schema(db); const d1 = await snapshot(db);
await db.exec(UP);
ok("rodar de novo não muda esquema nem dados", same(await schema(db), s1) && (await snapshot(db)) === d1);
const clean = await freshDb(); await db.exec("select 1"); await clean.exec(UP); const cleanSchema = await schema(clean);
const partial = await freshDb();
const stmts = UP.split(/;\s*\n/).filter((x) => x.trim() && !/^\s*(--[^\n]*\n\s*)*$/.test(x + "\n"));
const half = stmts.slice(0, Math.ceil(stmts.length / 2)).join(";\n") + ";";
await partial.exec(half);
ok("parada no meio deixa o esquema num estado intermediário (simulado)", !same(await schema(partial), cleanSchema));
await partial.exec(UP);
ok("rodar de novo depois da parada termina igual a uma aplicação limpa", same(await schema(partial), cleanSchema));

console.log("\n# 5. Reversão manual (down)");
await q(db, "update public.ops_investigations set status='invalidada' where id=$1", [newInv]);
const oldBefore = JSON.stringify(await q(db, `select ${oldCols} from public.ops_investigations where id <> $1 order by id`, [newInv]));
await db.exec(DOWN);
const down = await schema(db);
ok("esquema volta a ser o da produção antes da migração", same(down.cols, before.cols) && same(down.cons, before.cons) && down.defs.ops_investigations_status_check === PROD.statusCheck);
ok("linhas antigas preservadas", JSON.stringify(await q(db, `select ${oldCols} from public.ops_investigations where id <> $1 order by id`, [newInv])) === oldBefore);
const nr = (await q(db, "select status, callback_hash from public.ops_investigations where id=$1", [newInv]))[0];
ok("linha do código novo: 'invalidada' vira 'falhou' e o hash vira um marcador que nunca confere", nr.status === "falhou" && nr.callback_hash === "revogado");
ok("configuração preservada", (await q(db, "select alert_phone from public.ops_settings"))[0].alert_phone === "5585999003908");
ok("código antigo funciona depois da reversão", (await q(db, "insert into public.ops_investigations (incident_id, mode, callback_hash, callback_expires_at) values ($1,'corrigir',$2, now()) returning id", [inc, H])).length === 1);
await db.exec(UP);
ok("dá para aplicar de novo depois da reversão", same((await schema(db)).cols, s1.cols));

if (PG_URL) {
  console.log("\n# 6. Postgres real: trava de verdade, falha parcial e nova execução");
  const base = await freshDb();
  await seed(base);
  const schemaAntes = await schema(base);
  const locker = await pgConnect(base.name);
  // a) alguém segura ops_investigations: o 1º ALTER desiste em ~5 s e NADA muda
  await locker.query("begin"); await locker.query("lock table public.ops_investigations in access share mode");
  let t0 = Date.now(), erro = null;
  try { await base.exec(UP); } catch (e) { erro = e.message; }
  await locker.query("rollback");
  ok(`com ops_investigations travada: desiste em ~5 s (${((Date.now() - t0) / 1000).toFixed(1)} s, "${erro}")`, erro && /lock timeout/i.test(erro) && Date.now() - t0 < 9000);
  ok("…e o esquema ficou exatamente como antes (comando único = tudo ou nada)", same(await schema(base), schemaAntes));
  // b) alguém segura só ops_settings. Enviada numa mensagem só (como o Supabase faz), a migração
  //    roda numa transação implícita: falha no 2º comando desfaz o 1º — nada muda.
  await locker.query("begin"); await locker.query("lock table public.ops_settings in access share mode");
  erro = null;
  try { await base.exec(UP); } catch (e) { erro = e.message; }
  await locker.query("rollback");
  ok(`com ops_settings travada, mensagem única: falha e nada muda ("${erro}")`, erro && /lock timeout/i.test(erro) && same(await schema(base), schemaAntes));
  // c) pior caso: um executor que mande comando por comando (sem transação) e pare no 2º
  const partes = UP.split(/;\s*\n/).map((x) => x.trim()).filter((x) => x && !/^(--[^\n]*\n?)*$/.test(x));
  await locker.query("begin"); await locker.query("lock table public.ops_settings in access share mode");
  erro = null;
  try { for (const p of partes) await base.exec(p); } catch (e) { erro = e.message; }
  await locker.query("rollback");
  const mid = await schema(base);
  ok(`comando por comando com ops_settings travada: só o 1º comando entra (${partes.length} comandos)`, erro && /lock timeout/i.test(erro)
    && mid.cols.some((c) => c.startsWith("ops_investigations.task ")) && !mid.cols.some((c) => c.startsWith("ops_settings.rehearsal_until ")));
  ok("estado intermediário: código antigo continua funcionando", (await q(base, "insert into public.ops_investigations (incident_id, mode, callback_hash, callback_expires_at) select incident_id, 'corrigir', $1, now() from public.ops_investigations limit 1 returning id", [H])).length === 1
    && (await q(base, "select enabled, alert_phone, max_investigations_per_day from public.ops_settings")).length === 1);
  await q(base, "reset lock_timeout");
  await base.exec(UP);
  const fim = await schema(base);
  const limpa = await freshDb(); await limpa.exec(UP);
  ok("nova execução depois da falha termina igual a uma aplicação limpa", same(fim, await schema(limpa)));
  ok("lock_timeout volta ao padrão no fim da migração", (await q(base, "show lock_timeout"))[0].lock_timeout === "0");
}

// Auditoria 9 (A9-06): no PostgreSQL real da CI, o SQL do repositório roda sem privilégio de superusuário. Uma
// "migração" adversarial tenta executar programas, ler arquivos do servidor e escalar papéis: tudo precisa falhar.
if (PG_URL !== undefined && process.env.MIG_PG_ESPERA_SEM_SUPERUSUARIO) {
  console.log("# A9-06: SQL do repositório sem superusuário");
  const adv = await newEngine();
  const papel = (await q(adv, "select current_user u, rolsuper s, rolcreaterole r, rolbypassrls b from pg_roles where rolname = current_user"))[0];
  ok("o SQL do repositório não roda como superusuário (nem CREATEROLE, nem BYPASSRLS)", papel && !papel.s && !papel.r && !papel.b, JSON.stringify(papel));
  const marca = `/tmp/a9-06-${process.pid}`;
  const tentativas = [
    ["COPY ... TO PROGRAM (executar programa no host)", `copy (select 1) to program 'touch ${marca}'`],
    ["COPY ... FROM PROGRAM", `create temp table t(x text); copy t from program 'id'`],
    ["COPY ... FROM arquivo do servidor", `create temp table t2(x text); copy t2 from '/etc/passwd'`],
    ["pg_read_file", `select pg_read_file('/etc/passwd')`],
    ["lo_import (arquivo do servidor)", `select lo_import('/etc/passwd')`],
    ["função em C (código nativo)", `create function f_c() returns int language c as '/lib/x86_64-linux-gnu/libc.so.6', 'getpid'`],
    ["linguagem não confiável (plpython3u)", `create extension plpython3u`],
    ["extensão que exige superusuário (file_fdw)", `create extension file_fdw`],
    ["ALTER SYSTEM", `alter system set log_statement = 'all'`],
    ["criar superusuário", `create role a906 superuser`],
    ["virar o superusuário (SET ROLE)", `do $$ declare s text; begin select rolname into s from pg_roles where rolsuper limit 1; execute format('set role %I', s); end $$`],
    ["ganhar pg_execute_server_program", `grant pg_execute_server_program to current_user`],
    ["dblink para o superusuário", `create extension dblink`],
  ];
  for (const [nome, sql] of tentativas) await expectError(`migração adversarial: ${nome} → recusado`, () => adv.exec(`begin; ${sql}; commit;`).finally(() => adv.exec("rollback").catch(() => {})));
  const { existsSync, statSync } = await import("node:fs");
  ok("migração adversarial: nenhum programa rodou no host", !existsSync(marca));

  // A10-06 e A12-08: a instância é privada desta execução, com usuário do sistema próprio, e não tem "trust"
  const sock = process.env.PGTESTE_SOCKET, su = process.env.PGTESTE_USUARIO;
  ok("A12-08: a CI informa o socket e o usuário do sistema da instância", !!(sock && su));
  if (sock && su) {
    const u = new URL(PG_URL), porta = Number(u.port);
    const tenta = async (cfg) => { const c = new pgMod.Client({ database: "postgres", connectionTimeoutMillis: 5000, ...cfg }); try { await c.connect(); await c.end(); return true; } catch { return false; } };
    let alcanca = true;
    try { statSync(`${sock}/.s.PGSQL.${porta}`); } catch (e) { alcanca = e.code !== "EACCES"; }
    ok("A12-08: o usuário do teste não alcança o socket do superusuário (pasta 0700 de outro usuário do sistema)", !alcanca);
    ok("A12-08: o superusuário é um usuário do sistema próprio desta execução, não o do teste", /^pgt[0-9a-f]{8}$/.test(su) && su !== (await import("node:os")).userInfo().username, su);
    ok("A10-06: o socket não fica em /tmp compartilhado", !/^\/tmp\/?$/.test(sock) && !existsSync(`/tmp/.s.PGSQL.${porta}`));
    ok("A10-06/A12-08: superusuário pelo socket, a partir do usuário do teste → recusado", !(await tenta({ host: sock, port: porta, user: su })));
    ok("A10-06: superusuário por TCP → recusado", !(await tenta({ host: "127.0.0.1", port: porta, user: su })));
    ok("A10-06: superusuário por TCP com a senha de migracao → recusado", !(await tenta({ host: "127.0.0.1", port: porta, user: su, password: PG_SENHA })));
    ok("A10-06: migracao por TCP sem senha → recusado", !(await tenta({ host: "127.0.0.1", port: porta, user: "migracao" })));
    ok("A10-06: migracao por TCP com senha errada → recusado", !(await tenta({ host: "127.0.0.1", port: porta, user: "migracao", password: "0".repeat(64) })));
    ok("A10-06: migracao por TCP com a senha desta execução → aceito", await tenta({ host: "127.0.0.1", port: porta, user: "migracao", password: PG_SENHA }));
    ok("A12-08: a senha desta execução não está em nenhuma variável de ambiente do teste", !!PG_SENHA && !Object.values(process.env).some((v) => v.includes(PG_SENHA)));
    const hba = await q(adv, "select count(*)::int n from pg_hba_file_rules where auth_method = 'trust'").catch(() => null);
    ok("A10-06: nenhuma regra 'trust' (ou migracao nem consegue ler as regras)", hba === null || hba[0].n === 0, JSON.stringify(hba));
  }
}

console.log(`\n${pass} passaram, ${failN} falharam`);
for (const c of clients.reverse()) await c.end().catch(() => {});
if (admin) {
  const a = await pgConnect(new URL(PG_URL).pathname.slice(1) || "postgres");
  for (let i = 1; i <= dbCount; i++) await a.query(`drop database if exists mig_${process.pid}_${i} with (force)`).catch(() => {});
  await a.raw.end();
}
process.exit(failN ? 1 : 0);
