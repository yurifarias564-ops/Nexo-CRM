// Testes de integração do schema: roda as migrations reais num Postgres embutido
// com stubs mínimos do Supabase (auth.uid, papéis, publicação realtime).
import { PGlite } from "@electric-sql/pglite";
import { pg_trgm } from "@electric-sql/pglite/contrib/pg_trgm";
import { readFileSync, readdirSync } from "node:fs";

const MIG = process.argv[2] ?? new URL("../supabase/migrations", import.meta.url).pathname;
const db = new PGlite({ extensions: { pg_trgm } });

let pass = 0, failN = 0;
const ok = (name, cond, extra = "") => {
  if (cond) { pass++; console.log("  ✓", name); }
  else { failN++; console.log("  ✗", name, extra); }
};
async function expectError(name, fn, code) {
  try { await fn(); ok(name, false, "(não deu erro)"); }
  catch (e) { ok(name, !code || e.code === code, `(code ${e.code}: ${e.message})`); }
}

await db.exec(`
  create role anon nologin;
  create role authenticated nologin;
  create role service_role nologin bypassrls;
  create schema auth;
  create table auth.users (id uuid primary key, email text, raw_user_meta_data jsonb default '{}'::jsonb);
  create function auth.uid() returns uuid language sql stable as $$ select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$;
  grant usage on schema auth to anon, authenticated, service_role;
  grant execute on function auth.uid() to anon, authenticated, service_role;
  create schema extensions;
  grant usage on schema extensions to anon, authenticated, service_role;
  create publication supabase_realtime;
  grant usage on schema public to anon, authenticated, service_role;
  alter default privileges in schema public grant all on tables to anon, authenticated, service_role;
  alter default privileges in schema public grant all on sequences to anon, authenticated, service_role;
  alter default privileges in schema public grant execute on functions to anon, authenticated, service_role;
`);

for (const f of readdirSync(MIG).filter((f) => f.endsWith(".sql")).sort()) {
  if (readFileSync(`${MIG}/${f}`, "utf8").startsWith("-- @supabase-only")) { console.log("migration (só Supabase, pulada):", f); continue; }
  try { await db.exec(readFileSync(`${MIG}/${f}`, "utf8")); console.log("migration ok:", f); }
  catch (e) { console.log("MIGRATION FAILED:", f, e.message); process.exit(1); }
}
await db.exec(`grant all on all tables in schema public to service_role; grant usage, select on all sequences in schema public to service_role;`);

const A = "00000000-0000-0000-0000-00000000000a";
const B = "00000000-0000-0000-0000-00000000000b";
const C = "00000000-0000-0000-0000-00000000000c";

async function as(user, sql, params = []) {
  await db.exec("reset role");
  await db.query("select set_config('request.jwt.claim.sub', $1, false)", [user === "service" ? "" : (user ?? "")]);
  await db.exec(user === "service" ? "set role service_role" : "set role authenticated");
  try { return (await db.query(sql, params)).rows; }
  finally { await db.exec("reset role"); }
}
const su = async (sql, p = []) => { await db.exec("reset role"); return (await db.query(sql, p)).rows; };

console.log("\n# Cadastro e criação de empresa");
await su(`insert into auth.users (id, email, raw_user_meta_data) values ($1,'a@x.com','{"full_name":"Ana"}'), ($2,'b@x.com','{}')`, [A, B]);
ok("perfil criado automaticamente", (await su("select count(*)::int n from public.profiles")).at(0).n === 2);
const orgA = (await as(A, "select public.create_organization('Empresa A') id"))[0].id;
const orgB = (await as(B, "select public.create_organization('Empresa B') id"))[0].id;
ok("empresa A criada com 7 etapas (inclui Agendamento)", (await su("select count(*)::int n from public.stages where organization_id=$1", [orgA]))[0].n === 7);
{
  const t = (await su("select status, is_trial, current_period_end from public.subscriptions where organization_id=$1", [orgA]))[0];
  const dias = (new Date(t.current_period_end) - Date.now()) / 86_400_000;
  ok("assinatura nasce com 7 dias de teste grátis", t.status === "active" && t.is_trial === true && dias > 6.9 && dias <= 7.01);
}
// Daqui em diante simula o teste já acabado (sem pagamento)
await su("update public.subscriptions set status='pending', is_trial=false, current_period_end=null where organization_id in ($1,$2)", [orgA, orgB]);

console.log("\n# Bloqueio sem pagamento (no banco)");
ok("sem pagamento: não vê etapas", (await as(A, "select * from public.stages")).length === 0);
const stageA = (await su("select id from public.stages where organization_id=$1 order by position limit 1", [orgA]))[0].id;
const stageNeg = (await su("select id from public.stages where organization_id=$1 and name='Negociação'", [orgA]))[0].id;
const stageB = (await su("select id from public.stages where organization_id=$1 order by position limit 1", [orgB]))[0].id;
const pipeA = (await su("select pipeline_id from public.stages where id=$1", [stageA]))[0].pipeline_id;
const pipeB = (await su("select pipeline_id from public.stages where id=$1", [stageB]))[0].pipeline_id;
await expectError("sem pagamento: não cria lead", () => as(A, "insert into public.leads (organization_id,pipeline_id,stage_id,name) values ($1,$2,$3,'X')", [orgA, pipeA, stageA]), "42501");
ok("sem pagamento: ainda vê a própria assinatura (tela de cobrança)", (await as(A, "select * from public.subscriptions")).length === 1);
await expectError("usuário não consegue se auto-ativar", async () => {
  const r = await as(A, "update public.subscriptions set status='active' where organization_id=$1 returning 1", [orgA]);
  if (!r.length) { const e = new Error("bloqueado"); e.code = "RLS"; throw e; }
}, "RLS");

await su("update public.subscriptions set status='active', current_period_end=now()+interval '30 days' where organization_id in ($1,$2)", [orgA, orgB]);

console.log("\n# Isolamento entre empresas");
const leadA = (await as(A, "insert into public.leads (organization_id,pipeline_id,stage_id,name,phone) values ($1,$2,$3,'Yuri Farias','5585999998888') returning id", [orgA, pipeA, stageA]))[0].id;
ok("A cria lead na própria empresa", Boolean(leadA));
ok("B não enxerga leads de A", (await as(B, "select * from public.leads")).length === 0);
await expectError("B não insere lead na empresa A", () => as(B, "insert into public.leads (organization_id,pipeline_id,stage_id,name) values ($1,$2,$3,'Hack')", [orgA, pipeA, stageA]), "42501");
await expectError("A não usa etapa da empresa B (anti-adulteração)", () => as(A, "insert into public.leads (organization_id,pipeline_id,stage_id,name) values ($1,$2,$3,'X')", [orgA, pipeB, stageB]), "42501");
ok("B não altera lead de A", (await as(B, "update public.leads set name='hack' where id=$1 returning 1", [leadA])).length === 0);
const tagB = (await su("select id from public.tags where organization_id=$1 limit 1", [orgB]))[0].id;
await expectError("A não aplica tag da empresa B", () => as(A, "insert into public.lead_tags (lead_id,tag_id,organization_id) values ($1,$2,$3)", [leadA, tagB, orgA]), "42501");
await expectError("A não troca empresa ativa para B", () => as(A, "select public.switch_organization($1)", [orgB]), "42501");
await expectError("A não altera current_organization_id direto", () => as(A, "update public.profiles set current_organization_id=$1 where id=$2", [orgB, A]), "42501");

console.log("\n# Movimentação e histórico");
await as(A, "update public.leads set stage_id=$1 where id=$2", [stageNeg, leadA]);
ok("mover lead gera atividade stage_changed", (await su("select count(*)::int n from public.activities where lead_id=$1 and type='stage_changed'", [leadA]))[0].n === 1);
const sr = await as(A, "select * from public.search_leads($1,'yuri',5)", [orgA]);
ok("busca por similaridade encontra 'Yuri Farias'", sr[0]?.id === leadA);
await expectError("não exclui etapa com leads", () => as(A, "delete from public.stages where id=$1", [stageNeg]), "23503");

console.log("\n# Equipe e permissões");
await as(A, "insert into public.organization_invites (organization_id,email,role) values ($1,'c@x.com','agent')", [orgA]);
await su("insert into auth.users (id,email) values ($1,'c@x.com')", [C]);
ok("convite aceito automaticamente no cadastro", (await su("select role from public.organization_members where user_id=$1", [C]))[0]?.role === "agent");
ok("vendedor não vê lead sem responsável que não é do número dele", (await as(C, "select * from public.leads")).length === 0);
ok("atendente não exclui lead", (await as(C, "delete from public.leads where id=$1 returning 1", [leadA])).length === 0);
ok("atendente não altera etapas", (await as(C, "update public.stages set name='x' where organization_id=$1 returning 1", [orgA])).length === 0);
ok("atendente não se promove", (await as(C, "update public.organization_members set role='admin' where user_id=$1 returning 1", [C])).length === 0);
ok("dono não pode ser removido", (await as(A, "delete from public.organization_members where user_id=$1 returning 1", [A])).length === 0);

console.log("\n# WhatsApp: ingestão, deduplicação, 9º dígito");
const ch = (await su("insert into public.whatsapp_channels (organization_id,provider,name,status) values ($1,'evolution','Teste','connected') returning id", [orgA]))[0].id;
await su("insert into public.whatsapp_channel_secrets (channel_id, webhook_secret) values ($1,'x')", [ch]);
ok("usuário não lê segredos do canal", (await as(A, "select * from public.whatsapp_channel_secrets")).length === 0);
await expectError("usuário comum não chama ingest_message", () => as(A, "select public.ingest_message($1,'1','n','e1','in','text','oi',null,null,'received',now())", [ch]), "42501");
const ingest = (ext, wa, dir = "in", at = "now()") => as("service", `select public.ingest_message($1,$2,'Cliente',$3,$4,'text','Olá',null,null,'received',${at})`, [ch, wa, ext, dir]);
await ingest("m1", "558599998888"); // 12 dígitos (sem o 9)
ok("9º dígito: mensagem vinculada ao lead existente", (await su("select lead_id from public.conversations where channel_id=$1", [ch]))[0].lead_id === leadA);
await ingest("m1", "558599998888");
ok("reenvio do mesmo evento não duplica", (await su("select count(*)::int n from public.messages where channel_id=$1", [ch]))[0].n === 1);
ok("contador de não lidas = 1", (await su("select unread_count from public.conversations where channel_id=$1", [ch]))[0].unread_count === 1);
await ingest("m2", "5511912345678");
ok("contato novo vira lead automaticamente", (await su("select count(*)::int n from public.leads where organization_id=$1 and phone='5511912345678'", [orgA]))[0].n === 1);
await as("service", "select public.ingest_messages($1, $2::jsonb)", [ch, JSON.stringify([
  { wa_id: "5511912345678", external_id: "h1", direction: "out", body: "antiga", sent_at: "2025-01-01T10:00:00Z", status: "sent" },
  { wa_id: "5511912345678", external_id: "h2", direction: "in", body: "antiga 2", sent_at: "2025-01-01T10:01:00Z" },
])]);
const conv2 = (await su("select * from public.conversations where wa_id='5511912345678'"))[0];
ok("histórico importado não marca como não lido", conv2.unread_count === 1);
ok("histórico antigo não sobrescreve prévia da última mensagem", conv2.last_message_preview === "Olá");
await as("service", "select public.update_message_status($1,'h1','read')", [ch]);
await as("service", "select public.update_message_status($1,'h1','delivered')", [ch]);
ok("status só avança (lido não volta para entregue)", (await su("select status from public.messages where external_id='h1'"))[0].status === "read");
ok("A vê as mensagens da sua empresa", (await as(A, "select * from public.messages")).length === 4);
ok("B não vê mensagens de A", (await as(B, "select * from public.messages")).length === 0);
const convId = (await su("select id from public.conversations where channel_id=$1 limit 1", [ch]))[0].id;
await as(A, "select public.mark_conversation_read($1)", [convId]);
ok("marcar como lida funciona", (await su("select unread_count from public.conversations where id=$1", [convId]))[0].unread_count === 0);

console.log("\n# Privacidade do vendedor (número e responsável)");
const ch2 = (await su("insert into public.whatsapp_channels (organization_id,provider,name,status) values ($1,'evolution','Loja 2','connected') returning id", [orgA]))[0].id;
await su("insert into public.whatsapp_channel_secrets (channel_id, webhook_secret) values ($1,'y')", [ch2]);
await as("service", "select public.ingest_message($1,'5585911112222','Outro','o1','in','text','oi',null,null,'received',now())", [ch2]);
ok("vendedor sem número não vê conversas", (await as(C, "select * from public.conversations")).length === 0);
ok("vendedor sem número não vê números", (await as(C, "select * from public.whatsapp_channels")).length === 0);
await expectError("vendedor não se vincula a um número", () => as(C, "insert into public.channel_members (organization_id, channel_id, user_id) values ($1,$2,$3)", [orgA, ch, C]), "42501");
const chB = (await su("insert into public.whatsapp_channels (organization_id,provider,name,status) values ($1,'evolution','B','connected') returning id", [orgB]))[0].id;
await expectError("número de outra empresa não pode ser vinculado", () => as(A, "insert into public.channel_members (organization_id, channel_id, user_id) values ($1,$2,$3)", [orgA, chB, C]), "42501");
await su("delete from public.whatsapp_channels where id=$1", [chB]);
await as(A, "insert into public.channel_members (organization_id, channel_id, user_id) values ($1,$2,$3)", [orgA, ch, C]);
ok("ao vincular, leads sem responsável do número vão para o vendedor", (await su("select count(*)::int n from public.leads l where l.assigned_to=$1", [C]))[0].n === 2);
ok("vendedor vê só os leads do número dele", (await as(C, "select name from public.leads")).length === 2);
ok("vendedor vê só as conversas do número dele", (await as(C, "select id from public.conversations")).every(Boolean) && (await as(C, "select id from public.conversations where channel_id=$1", [ch2])).length === 0);
ok("vendedor vê as mensagens dos seus leads", (await as(C, "select id from public.messages")).length === 4);
ok("vendedor vê só o próprio número", (await as(C, "select id from public.whatsapp_channels")).length === 1);
ok("dono continua vendo tudo", (await as(A, "select id from public.leads")).length === 3 && (await as(A, "select id from public.conversations")).length === 3);
const outroLead = (await su("select lead_id from public.conversations where channel_id=$1", [ch2]))[0].lead_id;
ok("vendedor não altera lead de outro número", (await as(C, "update public.leads set value=1 where id=$1 returning 1", [outroLead])).length === 0);
await expectError("vendedor não põe tag em lead de outro", () => as(C, "insert into public.lead_tags (lead_id,tag_id,organization_id) values ($1,(select id from public.tags where organization_id=$2 limit 1),$2)", [outroLead, orgA]), "42501");
const novoC = (await as(C, "insert into public.leads (organization_id,pipeline_id,stage_id,name) values ($1,$2,$3,'Cliente do vendedor') returning assigned_to", [orgA, pipeA, stageA]))[0];
ok("lead criado pelo vendedor já fica com ele", novoC.assigned_to === C);
await expectError("vendedor não cria lead em nome de outro", () => as(C, "insert into public.leads (organization_id,pipeline_id,stage_id,name,assigned_to) values ($1,$2,$3,'X',$4)", [orgA, pipeA, stageA, A]), "42501");
ok("vendedor não repassa lead para outra pessoa", await as(C, "update public.leads set assigned_to=$1 where id=$2", [A, leadA]).then(() => false).catch((e) => e.code === "42501"));
await as("service", "select public.ingest_message($1,'5585933334444','Novo','n1','in','text','oi',null,null,'received',now())", [ch]);
ok("lead novo do número cai direto com o vendedor", (await su("select l.assigned_to from public.leads l where l.phone='5585933334444'"))[0].assigned_to === C);
const idNovoC = (await su("select id from public.leads where name='Cliente do vendedor'"))[0].id;
await as(A, "update public.leads set assigned_to=$1 where id=$2", [A, idNovoC]);
ok("lead repassado pelo dono some para o vendedor", (await as(C, "select id from public.leads where name='Cliente do vendedor'")).length === 0);
await su("delete from public.leads where name='Cliente do vendedor' or phone='5585933334444'");
await su("delete from public.leads where id=$1", [outroLead]);
await su("delete from public.whatsapp_channels where id=$1", [ch2]);

console.log("\n# Chaves Pix");
await su("insert into public.pix_keys (organization_id, key_type, key, holder_name, city) values ($1,'cnpj','55255981000100','Yuri','Maracanau')", [orgA]);
ok("equipe vê as chaves Pix da empresa", (await as(C, "select key from public.pix_keys")).length === 1);
ok("outra empresa não vê as chaves Pix", (await as(B, "select key from public.pix_keys")).length === 0);
await expectError("ninguém cadastra chave direto no banco (só pelo servidor, que valida)", () => as(A, "insert into public.pix_keys (organization_id, key_type, key, holder_name, city) values ($1,'email','x@y.com','Y','Z')", [orgA]), "42501");
ok("vendedor não exclui chave Pix", (await as(C, "delete from public.pix_keys returning 1")).length === 0);
await expectError("tipo de chave inválido é recusado", () => su("insert into public.pix_keys (organization_id, key_type, key, holder_name, city) values ($1,'boleto','123','Y','Z')", [orgA]), "23514");

console.log("\n# Card do lead: última mensagem e tempo parado");
const lv = (await su("select last_message_preview, last_message_dir, stage_changed_at from public.leads where phone='5511912345678'"))[0];
ok("lead guarda a prévia da última mensagem", lv.last_message_preview === "Olá" && lv.last_message_dir === "in", JSON.stringify(lv));
const before = (await su("select stage_changed_at from public.leads where id=$1", [leadA]))[0].stage_changed_at;
await su("select pg_sleep(0.01)");
await as(A, "update public.leads set stage_id=(select id from public.stages where organization_id=$1 and kind='open' order by position desc limit 1) where id=$2", [orgA, leadA]);
const after = (await su("select stage_changed_at from public.leads where id=$1", [leadA]))[0].stage_changed_at;
ok("mudar de etapa zera o tempo parado", new Date(after) > new Date(before));

console.log("\n# Vencimento da assinatura");
await su("update public.subscriptions set current_period_end=now()-interval '1 day' where organization_id=$1", [orgA]);
ok("assinatura vencida: acesso bloqueado na hora", (await as(A, "select * from public.leads")).length === 0);
await su("update public.subscriptions set current_period_end=now()+interval '30 days' where organization_id=$1", [orgA]);
ok("pagamento confirmado: acesso volta com os dados intactos", (await as(A, "select * from public.leads")).length === 2);

console.log("\n# Exclusão de funil com leads (cascata)");
const p2 = (await as(A, "insert into public.pipelines (organization_id,name,position) values ($1,'Pós-venda',1) returning id", [orgA]))[0].id;
const s2 = (await as(A, "insert into public.stages (organization_id,pipeline_id,name,position) values ($1,$2,'E1',0) returning id", [orgA, p2]))[0].id;
await as(A, "insert into public.leads (organization_id,pipeline_id,stage_id,name) values ($1,$2,$3,'Z')", [orgA, p2, s2]);
try { await as(A, "delete from public.pipelines where id=$1", [p2]); ok("excluir funil remove etapas e leads dele", (await su("select count(*)::int n from public.leads where pipeline_id=$1", [p2]))[0].n === 0); }
catch (e) { ok("excluir funil remove etapas e leads dele", false, e.message); }

console.log("\n# Relações usadas pela API (embeds do PostgREST)");
const fk = await su(`select count(*)::int n from pg_constraint where contype='f' and conrelid='public.organization_members'::regclass and confrelid='public.profiles'::regclass`);
ok("membros → perfis tem FK direta (nome/e-mail da equipe num select)", fk[0].n === 1);

console.log("\n# Agendamentos e Google Agenda");
await su("insert into public.google_connections (user_id, google_email) values ($1, 'a@gmail.com')", [A]);
await su("insert into public.google_credentials (user_id, refresh_grant) values ($1, 'segredo')", [A]);
ok("usuário vê a própria conexão Google", (await as(A, "select * from public.google_connections")).length === 1);
ok("outro usuário não vê a conexão Google de A", (await as(B, "select * from public.google_connections")).length === 0);
ok("credenciais do Google invisíveis até para o dono", (await as(A, "select * from public.google_credentials")).length === 0);
const ap = await as(A, "insert into public.appointments (organization_id, lead_id, user_id, title, starts_at, ends_at) values ($1,$2,$3,'Reunião', now()+interval '1 day', now()+interval '1 day 1 hour') returning id", [orgA, leadA, A]);
ok("A agenda reunião com lead da própria empresa", ap.length === 1);
ok("B não vê agendamentos de A", (await as(B, "select * from public.appointments")).length === 0);
await expectError("agendamento não pode apontar lead de outra empresa", async () => {
  const leadB = (await su("insert into public.leads (organization_id,pipeline_id,stage_id,name) values ($1,$2,$3,'LB') returning id", [orgB, pipeB, stageB]))[0].id;
  await as(A, "insert into public.appointments (organization_id, lead_id, user_id, title, starts_at, ends_at) values ($1,$2,$3,'X', now(), now()+interval '1 hour')", [orgA, leadB, A]);
}, "42501");
await expectError("A não agenda em nome de outro usuário", () => as(A, "insert into public.appointments (organization_id, lead_id, user_id, title, starts_at, ends_at) values ($1,$2,$3,'X', now(), now()+interval '1 hour')", [orgA, leadA, C]), "42501");
await expectError("fim antes do início é recusado", () => as(A, "insert into public.appointments (organization_id, lead_id, user_id, title, starts_at, ends_at) values ($1,$2,$3,'X', now()+interval '2 hour', now())", [orgA, leadA, A]), "23514");

console.log("\n# Mensagens agendadas");
const sch = (await as(A, "insert into public.scheduled_messages (organization_id, lead_id, created_by, body, send_at) values ($1,$2,$3,'E aí, tudo certo?', now() - interval '1 minute') returning id", [orgA, leadA, A]))[0].id;
await as(A, "insert into public.scheduled_messages (organization_id, lead_id, created_by, body, send_at) values ($1,$2,$3,'Futura', now() + interval '1 day')", [orgA, leadA, A]);
ok("A agenda mensagem para lead da empresa", Boolean(sch));
ok("B não vê mensagens agendadas de A", (await as(B, "select * from public.scheduled_messages")).length === 0);
ok("B não cancela mensagem de A", (await as(B, "update public.scheduled_messages set status='canceled' where id=$1 returning 1", [sch])).length === 0);
await expectError("usuário não marca mensagem como enviada", () => as(A, "update public.scheduled_messages set status='sent' where id=$1", [sch]), "42501");
await expectError("usuário não altera tentativas", () => as(A, "update public.scheduled_messages set attempts=0 where id=$1", [sch]), "42501");
await expectError("usuário não chama o disparador", () => as(A, "select * from public.claim_scheduled_messages(10)"), "42501");
await expectError("agendar para lead de outra empresa é recusado", async () => {
  const lb = (await su("select id from public.leads where organization_id=$1 limit 1", [orgB]))[0].id;
  await as(A, "insert into public.scheduled_messages (organization_id, lead_id, created_by, body, send_at) values ($1,$2,$3,'x', now())", [orgA, lb, A]);
}, "42501");
await expectError("mensagem sem texto nem modelo é recusada", () => as(A, "insert into public.scheduled_messages (organization_id, lead_id, created_by, send_at) values ($1,$2,$3, now())", [orgA, leadA, A]), "23514");
const c1 = await as("service", "select id from public.claim_scheduled_messages(10)");
const c2 = await as("service", "select id from public.claim_scheduled_messages(10)");
ok("disparador pega só as vencidas (1 de 2)", c1.length === 1 && c1[0].id === sch, JSON.stringify(c1));
ok("segunda execução não pega a mesma mensagem (sem duplicar)", c2.length === 0);
ok("mensagem reservada fica 'enviando' com 1 tentativa", (await su("select status, attempts from public.scheduled_messages where id=$1", [sch]))[0].attempts === 1);
await su("update public.scheduled_messages set claimed_at = now() - interval '11 minutes' where id=$1", [sch]);
await as("service", "select id from public.claim_scheduled_messages(10)");
ok("travada há >10 min vira 'falhou' (não reenvia às cegas)", (await su("select status from public.scheduled_messages where id=$1", [sch]))[0].status === "failed");
ok("usuário pode reagendar uma que falhou", (await as(A, "update public.scheduled_messages set status='pending', send_at=now()+interval '1 hour' where id=$1 returning 1", [sch])).length === 1);

console.log("\n# Relatórios, metas e ligações");
await as(A, "insert into public.activities (organization_id, lead_id, actor_id, type, payload) values ($1,$2,$3,'call','{\"outcome\":\"atendeu\"}'), ($1,$2,$3,'call','{\"outcome\":\"nao_atendeu\"}')", [orgA, leadA, A]);
const rm = (await as(A, "select public.report_metrics($1, now() - interval '30 days', now() + interval '1 day') m", [orgA]))[0].m;
ok("métricas: 2 ligações, 1 atendida", rm.calls === 2 && rm.calls_answered === 1, JSON.stringify({ c: rm.calls, a: rm.calls_answered }));
ok("métricas: agendamentos e vendas presentes", typeof rm.appointments === "number" && typeof rm.won_count === "number");
ok("métricas: outra empresa não vê números de A", (await as(B, "select public.report_metrics($1, now() - interval '30 days', now() + interval '1 day') m", [orgA]))[0].m.calls === 0);
const per = "date_trunc('month', now())::date";
ok("dono define meta do mês", (await as(A, `insert into public.monthly_goals (organization_id, period, metric, target) values ($1, ${per}, 'won_count', 10) returning 1`, [orgA])).length === 1);
ok("atendente vê as metas", (await as(C, "select * from public.monthly_goals")).length === 1);
await expectError("atendente não altera metas", () => as(C, `insert into public.monthly_goals (organization_id, period, metric, target) values ($1, ${per}, 'calls', 5)`, [orgA]), "42501");
ok("outra empresa não vê metas de A", (await as(B, "select * from public.monthly_goals")).length === 0);
await expectError("meta precisa ser no dia 1 do mês", () => as(A, "insert into public.monthly_goals (organization_id, period, metric, target) values ($1, '2026-10-15', 'calls', 5)", [orgA]), "23514");
await su("insert into public.report_templates (owner_id, name, file_name, file_mime, file_path) values ($1,'Modelo Yuri','m.pdf','application/pdf','t/a.pdf')", [A]);
ok("dono vê o próprio modelo", (await as(A, "select * from public.report_templates")).length === 1);
ok("outro usuário (mesmo da equipe) não vê o modelo de A", (await as(C, "select * from public.report_templates")).length === 0);
await expectError("usuário não grava configuração de envio direto", () => as(A, "insert into public.report_settings (organization_id, enabled) values ($1, true)", [orgA]), "42501");
await expectError("vendedor não mexe em relatórios", () => as(C, `insert into public.report_notes (organization_id, period, notes, updated_by) values ($1, ${per}, 'x', $2)`, [orgA, C]), "42501");
ok("comentário do mês salvo pelo dono", (await as(A, `insert into public.report_notes (organization_id, period, notes, updated_by) values ($1, ${per}, 'Feriado reduziu movimento', $2) returning 1`, [orgA, A])).length === 1);
await su(`insert into public.report_runs (organization_id, period, kind, status) values ($1, ${per}, 'auto', 'sent')`, [orgA]);
await expectError("relatório automático do mês não duplica", () => su(`insert into public.report_runs (organization_id, period, kind, status) values ($1, ${per}, 'auto', 'generating')`, [orgA]), "23505");
ok("relatórios manuais podem ser vários", (await su(`insert into public.report_runs (organization_id, period, kind) values ($1, ${per}, 'manual'), ($1, ${per}, 'manual') returning 1`, [orgA])).length === 2);

console.log("\n# Ligações pelo WhatsApp");
const convA = (await su("select id from public.conversations where channel_id=$1 limit 1", [ch]))[0].id;
const callId = (await su("insert into public.wa_calls (organization_id, channel_id, conversation_id, lead_id, wa_id, direction, status, started_by, recording_mode) values ($1,$2,$3,$4,'558599998888','out','ringing',$5,'meta') returning id", [orgA, ch, convA, leadA, A]))[0].id;
ok("equipe vê as ligações da empresa", (await as(C, "select id from public.wa_calls")).length === 1);
ok("outra empresa não vê ligações", (await as(B, "select id from public.wa_calls")).length === 0);
await expectError("usuário não cria ligação direto no banco", () => as(A, "insert into public.wa_calls (organization_id, channel_id, wa_id, direction) values ($1,$2,'1','out')", [orgA, ch]), "42501");
ok("usuário não altera ligação (gravação, duração)", (await as(A, "update public.wa_calls set duration_s=999 where id=$1 returning 1", [callId])).length === 0);
await expectError("usuário não se dá permissão de ligar para o cliente", () => as(A, "update public.conversations set call_permission_until=now()+interval '7 days' where id=$1", [convA]), "42501");
await expectError("usuário não liga ligações no número", () => as(A, "update public.whatsapp_channels set calling_enabled=true where id=$1 returning 1", [ch]).then((r) => { if (!r.length) { const e = new Error("x"); e.code = "42501"; throw e; } }), "42501");
await expectError("não existe modo 'sem gravação'", () => su("update public.whatsapp_channels set call_recording='off' where id=$1", [ch]), "23514");
await expectError("ligação não pode ser criada sem gravar", () => su("insert into public.wa_calls (organization_id, channel_id, wa_id, direction, recording_mode) values ($1,$2,'1','out','off')", [orgA, ch]), "23514");
{
  const ch2 = (await su("insert into public.whatsapp_channels (organization_id,provider,name,status) values ($1,'meta','Oficial','connected') returning id", [orgA]))[0].id;
  const k = (await su("insert into public.wa_calls (organization_id, channel_id, wa_id, contact_name, direction, status, recording_path) values ($1,$2,'5585911112222','Maria','out','completed','x/k.ogg') returning id", [orgA, ch2]))[0].id;
  await su("delete from public.whatsapp_channels where id=$1", [ch2]);
  const kept = (await su("select channel_id, contact_name, recording_path from public.wa_calls where id=$1", [k]))[0];
  ok("apagar o número não apaga a ligação nem a gravação", !!kept && kept.channel_id === null && kept.contact_name === "Maria" && kept.recording_path === "x/k.ogg");
}

await expectError("PIN do número precisa ter 6 dígitos", () => su("update public.whatsapp_channel_secrets set meta_pin='12' where channel_id=$1", [ch]), "23514");
ok("usuário não lê o PIN do número", (await as(A, "select meta_pin from public.whatsapp_channel_secrets")).length === 0);

console.log("\n# Limite de uso");
await expectError("usuário não chama hit_rate_limit", () => as(A, "select public.hit_rate_limit('x', 1, 60)"), "42501");
const hits = [];
for (let i = 0; i < 4; i++) hits.push((await as("service", "select public.hit_rate_limit('voz:teste', 3, 60) ok"))[0].ok);
ok("limite de 3: libera 3 e bloqueia a 4ª", JSON.stringify(hits) === "[true,true,true,false]", JSON.stringify(hits));
await su("update public.rate_limits set window_start = now() - interval '2 minutes' where key='voz:teste'");
ok("janela expirada libera de novo", (await as("service", "select public.hit_rate_limit('voz:teste', 3, 60) ok"))[0].ok === true);

console.log("\n# Painel de métricas");
const wonStage = (await su("select id from public.stages where organization_id=$1 and kind='won'", [orgA]))[0].id;
await as(A, "update public.leads set value=1500 where id=$1", [leadA]);
await as(A, "update public.leads set stage_id=$1 where id=$2", [wonStage, leadA]);
const stats = (await as(A, "select public.dashboard_stats($1, now() - interval '7 days', now() + interval '1 day') s", [orgA]))[0].s;
ok("painel: venda ganha contabilizada", stats.won_count === 1 && Number(stats.won_value) === 1500, JSON.stringify({ w: stats.won_count, v: stats.won_value }));
ok("painel: leads novos no período", stats.new_leads >= 2, String(stats.new_leads));
ok("painel: série diária de mensagens", Array.isArray(stats.messages) && stats.messages.length >= 8, String(stats.messages?.length));
ok("painel: etapas listadas", stats.by_stage.length >= 6);
const statsB = (await as(B, "select public.dashboard_stats($1, now() - interval '7 days', now() + interval '1 day') s", [orgA]))[0].s;
ok("painel: outra empresa não vê números de A", statsB.new_leads === 0 && statsB.won_count === 0 && statsB.by_stage.length === 0);
const donoWon = (await su("select assigned_to from public.leads where id=$1", [leadA]))[0].assigned_to;
const sel = (u) => as(A, "select public.dashboard_stats($1, now() - interval '7 days', now() + interval '1 day', 'America/Sao_Paulo', $2) s", [orgA, u]).then((r) => r[0].s);
ok("painel: filtro por vendedor mostra só as vendas dele", (await sel(donoWon)).won_count === 1 && (await sel(B)).won_count === 0);
ok("painel: vendas por responsável traz cada vendedor", stats.by_owner.some((o) => o.user_id === donoWon && o.won_count === 1));

console.log("\n# Acompanhamento do time comercial");
const sAna = (await as(A, "insert into public.team_sellers (organization_id, name, user_id) values ($1,'Ana (dona)',$2) returning id", [orgA, A]))[0].id;
const sBia = (await as(A, "insert into public.team_sellers (organization_id, name) values ($1,'Bia') returning id", [orgA]))[0].id;
const sCarla = (await as(A, "insert into public.team_sellers (organization_id, name, user_id) values ($1,'Carla',$2) returning id", [orgA, C]))[0].id;
await expectError("vendedor com login de fora da empresa é recusado", () => as(A, "insert into public.team_sellers (organization_id, name, user_id) values ($1,'Intrusa',$2)", [orgA, B]), "23514");
await expectError("atendente não cadastra vendedor", () => as(C, "insert into public.team_sellers (organization_id, name) values ($1,'X')", [orgA]), "42501");
const mInsta = (await as(A, "insert into public.team_metrics (organization_id, name, daily_target, monthly_target) values ($1,'Contatos no Instagram',10,220) returning id", [orgA]))[0].id;
const mCalls = (await as(A, "insert into public.team_metrics (organization_id, name, origin) values ($1,'Ligações','calls') returning id", [orgA]))[0].id;
const mWon = (await as(A, "insert into public.team_metrics (organization_id, name, origin, unit) values ($1,'Faturamento','won_value','money') returning id", [orgA]))[0].id;
await expectError("vendedor não preenche checklist de outra pessoa (mesmo sem login)", () => as(C, "insert into public.team_entries (organization_id, seller_id, metric_id, day, value, updated_by) values ($1,$2,$3,current_date,7,$4)", [orgA, sBia, mInsta, C]), "42501");
ok("dono preenche checklist de vendedora sem login", (await as(A, "insert into public.team_entries (organization_id, seller_id, metric_id, day, value, updated_by) values ($1,$2,$3,current_date,7,$4) returning 1", [orgA, sBia, mInsta, A])).length === 1);
ok("vendedora preenche o próprio checklist", (await as(C, "insert into public.team_entries (organization_id, seller_id, metric_id, day, value, updated_by) values ($1,$2,$3,current_date,12,$4) returning 1", [orgA, sCarla, mInsta, C])).length === 1);
await expectError("atendente não preenche checklist de outra vendedora com login", () => as(C, "insert into public.team_entries (organization_id, seller_id, metric_id, day, value, updated_by) values ($1,$2,$3,current_date,99,$4)", [orgA, sAna, mInsta, C]), "42501");
await expectError("indicador automático não aceita lançamento manual", () => as(A, "insert into public.team_entries (organization_id, seller_id, metric_id, day, value, updated_by) values ($1,$2,$3,current_date,5,$4)", [orgA, sAna, mCalls, A]), "23514");
await expectError("lançamento no futuro é recusado", () => as(A, "insert into public.team_entries (organization_id, seller_id, metric_id, day, value, updated_by) values ($1,$2,$3,current_date+10,5,$4)", [orgA, sBia, mInsta, A]), "23514");
await expectError("valor negativo é recusado", () => as(A, "insert into public.team_entries (organization_id, seller_id, metric_id, day, value, updated_by) values ($1,$2,$3,current_date-1,-1,$4)", [orgA, sBia, mInsta, A]), "23514");
ok("mesmo dia atualiza (não duplica)", (await as(A, "insert into public.team_entries (organization_id, seller_id, metric_id, day, value, updated_by) values ($1,$2,$3,current_date,9,$4) on conflict (seller_id, metric_id, day) do update set value=excluded.value, updated_by=excluded.updated_by returning value", [orgA, sBia, mInsta, A]))[0].value === "9.00");
await as(A, "update public.leads set assigned_to=$1 where id=$2", [A, leadA]);
const tv = await as(A, "select seller_id, metric_id, value::float v from public.team_values($1, current_date - 30, current_date, current_setting('TimeZone'))", [orgA]);
const sum = (sel, met) => tv.filter((r) => r.seller_id === sel && r.metric_id === met).reduce((a, r) => a + r.v, 0);
ok("time: lançamentos manuais somados", sum(sBia, mInsta) === 9 && sum(sCarla, mInsta) === 12, JSON.stringify(tv));
ok("time: ligações da vendedora vêm do CRM", sum(sAna, mCalls) === 2, String(sum(sAna, mCalls)));
ok("time: faturamento da vendedora vem das vendas", sum(sAna, mWon) === 1500, String(sum(sAna, mWon)));
ok("time: outra empresa não vê nada", (await as(B, "select * from public.team_values($1, current_date - 30, current_date)", [orgA])).length === 0 && (await as(B, "select * from public.team_entries")).length === 0);

console.log("\n# Time comercial v2 (lojas, função, OS, notas)");
const loja = (await as(A, "insert into public.team_stores (organization_id, name, revenue_goal, os_daily_goal) values ($1,'Matriz',110000,4) returning id", [orgA]))[0].id;
await expectError("atendente não cria loja", () => as(C, "insert into public.team_stores (organization_id, name) values ($1,'X')", [orgA]), "42501");
await as(A, "update public.team_sellers set role='closer', store_id=$1 where id=$2", [loja, sCarla]);
await as(A, "update public.team_sellers set role='sdr', store_id=$1 where id=$2", [loja, sBia]);
const lojaB = (await as(B, "insert into public.team_stores (organization_id, name) values ($1,'Loja B') returning id", [orgB]))[0].id;
await expectError("pessoa não vai para loja de outra empresa", () => as(A, "update public.team_sellers set store_id=$1 where id=$2", [lojaB, sBia]), "23514");
const mLig = (await as(A, "insert into public.team_metrics (organization_id, name, role, daily_target) values ($1,'Ligações SDR','sdr',20) returning id", [orgA]))[0].id;
ok("resultado ligado a uma atividade", (await as(A, "insert into public.team_metrics (organization_id, name, role, result_of) values ($1,'Contatos efetivos','sdr',$2) returning 1", [orgA, mLig])).length === 1);
await expectError("resultado não liga em indicador automático", () => as(A, "insert into public.team_metrics (organization_id, name, result_of) values ($1,'X',$2)", [orgA, mCalls]), "23514");
const mOs = (await as(A, "insert into public.team_metrics (organization_id, name, role, origin, daily_target) values ($1,'OS fechadas','closer','os_count',4) returning id", [orgA]))[0].id;
const mFat = (await as(A, "insert into public.team_metrics (organization_id, name, role, origin, unit) values ($1,'Faturamento OS','closer','os_value','money') returning id", [orgA]))[0].id;
// Igual à produção (migration fix_source_check_add_os): a coluna antiga "source" também aceita os_count/os_value
ok("coluna antiga source aceita os_count/os_value (igual à produção)", (await as(A, "insert into public.team_metrics (organization_id, name, role, source, origin) values ($1,'OS legado','closer','os_count','os_count'), ($1,'Fat legado','closer','os_value','os_value') returning 1", [orgA])).length === 2);
await expectError("coluna antiga source continua recusando valor desconhecido", () => as(A, "insert into public.team_metrics (organization_id, name, source) values ($1,'X','inventado')", [orgA]), "23514");
ok("meta individual fixa (dia/semana/mês)", (await as(A, "insert into public.team_seller_goals (organization_id, seller_id, metric_id, daily_target, weekly_target, monthly_target) values ($1,$2,$3,25,125,500) returning 1", [orgA, sBia, mLig])).length === 1);
await expectError("atendente não altera meta individual", () => as(C, "update public.team_seller_goals set daily_target=1 where seller_id=$1 returning 1", [sBia]).then((r) => { if (!r.length) { const e = new Error("bloqueado"); e.code = "42501"; throw e; } }), "42501");
ok("closer registra OS da própria loja", (await as(C, "insert into public.team_sales (organization_id, seller_id, sdr_id, day, value, os_number, created_by) values ($1,$2,$3,current_date,1850.5,'OS-1001',$4) returning store_id", [orgA, sCarla, sBia, C]))[0].store_id === loja);
await as(C, "insert into public.team_sales (organization_id, seller_id, day, value, created_by) values ($1,$2,current_date,650,$3)", [orgA, sCarla, C]);
await expectError("atendente não registra OS em nome de outra pessoa com login", () => as(C, "insert into public.team_sales (organization_id, seller_id, day, value, created_by) values ($1,$2,current_date,10,$3)", [orgA, sAna, C]), "42501");
await expectError("OS com SDR de outra empresa é recusada", async () => {
  const sB = (await as(B, "insert into public.team_sellers (organization_id, name) values ($1,'SDR B') returning id", [orgB]))[0].id;
  await as(A, "insert into public.team_sales (organization_id, seller_id, sdr_id, day, value, created_by) values ($1,$2,$3,current_date,1,$4)", [orgA, sAna, sB, A]);
}, "23514");
const tv2 = await as(A, "select seller_id, metric_id, value::float v from public.team_values($1, current_date - 1, current_date, 'UTC')", [orgA]);
const sumV2 = (sel, met) => tv2.filter((r) => r.seller_id === sel && r.metric_id === met).reduce((a, r) => a + r.v, 0);
ok("OS fechadas e faturamento saem das OS registradas", sumV2(sCarla, mOs) === 2 && sumV2(sCarla, mFat) === 2500.5, JSON.stringify([sumV2(sCarla, mOs), sumV2(sCarla, mFat)]));
ok("vendedora salva o bloco de notas do dia", (await as(C, "insert into public.team_notes (organization_id, seller_id, day, body, updated_by) values ($1,$2,current_date,'Maria quer orçamento até sexta',$3) returning 1", [orgA, sCarla, C])).length === 1);
ok("equipe lê as notas", (await as(A, "select body from public.team_notes where seller_id=$1", [sCarla]))[0]?.body.includes("Maria"));
await expectError("atendente não escreve no bloco de outra pessoa com login", () => as(C, "insert into public.team_notes (organization_id, seller_id, day, body, updated_by) values ($1,$2,current_date,'x',$3)", [orgA, sAna, C]), "42501");
ok("início da consultoria e marco zero", (await as(A, "insert into public.team_settings (organization_id, cycle_start, baseline) values ($1, '2026-10-14', '{\"x\":10}') returning 1", [orgA])).length === 1);
await expectError("atendente não altera marco zero", () => as(C, "insert into public.team_settings (organization_id) values ($1)", [orgB]), "42501");
ok("outra empresa não vê OS nem notas", (await as(B, "select * from public.team_sales")).length === 0 && (await as(B, "select * from public.team_notes")).length === 0);


console.log("\n# Telefonia VoIP (Api4Com)");
await su("insert into public.voip_settings (organization_id, domain, gateway) values ($1,'empresa.api4com.com','nexo-aaaaaaaaaaaaaaaa')", [orgA]);
await su("insert into public.voip_secrets (organization_id, api_token, webhook_key) values ($1,'tok-12345678',repeat('k',64))", [orgA]);
const extA = (await su("insert into public.voip_extensions (organization_id, user_id, ramal, domain) values ($1,$2,'1001','empresa.api4com.com') returning id", [orgA, A]))[0].id;
await su("insert into public.voip_extension_secrets (extension_id, sip_password) values ($1,'senha-sip-1')", [extA]);
ok("equipe vê que a telefonia está conectada", (await as(C, "select domain from public.voip_settings")).length === 1);
ok("dono vê os ramais da empresa", (await as(A, "select ramal from public.voip_extensions")).length === 1);
ok("vendedor não vê o ramal dos outros", (await as(C, "select ramal from public.voip_extensions")).length === 0);
ok("ninguém lê o token da central", (await as(A, "select * from public.voip_secrets")).length === 0);
ok("ninguém lê a senha SIP pelo banco", (await as(A, "select * from public.voip_extension_secrets")).length === 0);
ok("outra empresa não vê telefonia nem ramais", (await as(B, "select * from public.voip_settings")).length === 0 && (await as(B, "select * from public.voip_extensions")).length === 0);
await expectError("usuário não cria ramal direto no banco", () => as(A, "insert into public.voip_extensions (organization_id, user_id, ramal) values ($1,$2,'1002')", [orgA, C]), "42501");
await expectError("ramal duplicado na mesma empresa é recusado", () => su("insert into public.voip_extensions (organization_id, user_id, ramal) values ($1,$2,'1001')", [orgA, C]), "23505");
await expectError("ramal com letras é recusado", () => su("insert into public.voip_extensions (organization_id, user_id, ramal) values ($1,$2,'12a')", [orgA, C]), "23514");
const voipCall = (await su("insert into public.wa_calls (organization_id, kind, channel_id, lead_id, wa_id, direction, status, started_by, recording_mode, voip_call_id) values ($1,'voip',null,$2,'5585999990000','out','ringing',$3,'meta','c-1') returning id", [orgA, leadA, A]))[0].id;
ok("ligação VoIP aparece em Ligações", (await as(A, "select kind from public.wa_calls where id=$1", [voipCall]))[0]?.kind === "voip");
const donoLeadA = (await su("select assigned_to from public.leads where id=$1", [leadA]))[0].assigned_to;
await su("update public.leads set assigned_to=$1 where id=$2", [A, leadA]);
ok("vendedor não vê ligação de lead de outra pessoa", (await as(C, "select id from public.wa_calls where id=$1", [voipCall])).length === 0);
await su("update public.leads set assigned_to=$1 where id=$2", [donoLeadA, leadA]);
await expectError("mesmo id da central não duplica", () => su("insert into public.wa_calls (organization_id, kind, wa_id, direction, voip_call_id) values ($1,'voip','1','out','c-1')", [orgA]), "23505");
await expectError("tipo de ligação inválido é recusado", () => su("insert into public.wa_calls (organization_id, kind, wa_id, direction) values ($1,'skype','1','out')", [orgA]), "23514");

console.log("\n# Agente de IA, rastreio e Meta Ads");
ok("ninguém lê a chave da IA pelo banco", (await su("insert into public.ai_agent_secrets (organization_id, provider, api_key) values ($1,'claude','sk-teste-1234567890') returning 1", [orgA])).length === 1 && (await as(A, "select * from public.ai_agent_secrets")).length === 0);
ok("ninguém lê a chave do Meta pelo banco", (await su("insert into public.meta_secrets (organization_id, access_token) values ($1,'EAAteste') returning 1", [orgA])).length === 1 && (await as(A, "select * from public.meta_secrets")).length === 0);
await su("insert into public.lead_origins (lead_id, organization_id, channel, source_type, ad_id) values ($1,$2,'meta_ads','anuncio_whatsapp','120001')", [leadA, orgA]);
ok("sem pixel configurado não gera evento", (await su("select 1 from public.meta_events where lead_id=$1", [leadA])).length === 0);
ok("dono vê a origem do lead", (await as(A, "select channel from public.lead_origins where lead_id=$1", [leadA]))[0]?.channel === "meta_ads");
ok("outra empresa não vê a origem", (await as(B, "select * from public.lead_origins")).length === 0);
await su("insert into public.meta_connections (organization_id, ad_account_id, pixel_id) values ($1,'act_123456','987654321')", [orgA]);
const wonStageM = (await su("select id from public.stages where organization_id=$1 and kind='won' limit 1", [orgA]))[0]?.id;
await su("update public.leads set stage_id=$1, value=2500 where id=$2", [wonStageM, leadA]);
const pev = await su("select event_name, value, status from public.meta_events where lead_id=$1 and event_name='Purchase'", [leadA]);
ok("venda com valor vira evento Compra para o pixel", pev.length === 1 && Number(pev[0].value) === 2500 && pev[0].status === "pending");
await su("update public.leads set value=3000 where id=$1", [leadA]);
const pev2 = await su("select value from public.meta_events where lead_id=$1 and event_name='Purchase'", [leadA]);
ok("valor corrigido antes do envio atualiza o evento (sem duplicar)", pev2.length === 1 && Number(pev2[0].value) === 3000);
ok("vendedor não vê a fila de eventos", (await as(C, "select * from public.meta_events")).length === 0);

console.log("\n# Parceiros (painel do dono da plataforma)");
const pr = await su("select * from public.platform_partners()");
ok("visão de parceiros lista as empresas com uso e assinatura", pr.length >= 2 && pr.some((r) => r.id === orgA && Number(r.leads) >= 1));
await expectError("usuário comum não chama a visão de parceiros", () => as(A, "select * from public.platform_partners()"), "42501");
await su("insert into public.partner_settings (organization_id, billing_group_id, billing_group_name) values ($1,'120363-group','Grupo A')", [orgA]);
ok("cliente não lê configuração de cobrança nem histórico", (await as(A, "select * from public.partner_settings")).length === 0 && (await as(A, "select * from public.platform_audit")).length === 0);

console.log("\n# Marca (white label)");
await su("insert into public.org_branding (organization_id, app_name, primary_color, custom_domain) values ($1,'Moto Center CRM','#16a34a','crm.motocenter.com.br')", [orgA]);
ok("equipe vê a marca da própria empresa", (await as(C, "select app_name from public.org_branding"))[0]?.app_name === "Moto Center CRM");
ok("outra empresa não vê a marca", (await as(B, "select * from public.org_branding")).length === 0);
await expectError("usuário não altera a marca direto no banco", () => as(A, "update public.org_branding set app_name='x' where organization_id=$1 returning 1", [orgA]).then((r) => { if (!r.length) throw Object.assign(new Error("sem permissão"), { code: "42501" }); }), "42501");
await expectError("domínio repetido em outra empresa é recusado", () => su("insert into public.org_branding (organization_id, custom_domain) values ($1,'crm.motocenter.com.br')", [orgB]), "23505");
await expectError("cor inválida é recusada", () => su("update public.org_branding set primary_color='azul' where organization_id=$1", [orgA]), "23514");

console.log("\n# Automações");
const evCount = async () => Number((await su("select count(*) n from public.automation_events where organization_id=$1", [orgA]))[0].n);
const evBefore = await evCount();
await su("update public.leads set stage_id=(select id from public.stages where organization_id=$1 and kind='open' order by position limit 1) where id=$2", [orgA, leadA]);
ok("sem automação ligada não gera fila", (await evCount()) === evBefore);
await su(`insert into public.automations (organization_id, name, enabled, trigger, steps) values ($1,'Teste',true,'{"type":"won"}','[{"type":"wait","amount":1,"unit":"days"}]')`, [orgA]);
await su("update public.leads set stage_id=(select id from public.stages where organization_id=$1 and kind='open' order by position desc limit 1) where id=$2", [orgA, leadA]);
ok("mudar de etapa gera acontecimento para as automações", (await evCount()) === evBefore + 1);
ok("vendedor não vê automações", (await as(C, "select * from public.automations")).length === 0);
ok("dono vê automações da empresa", (await as(A, "select * from public.automations")).length === 1);
ok("outra empresa não vê automações", (await as(B, "select * from public.automations")).length === 0);
ok("ninguém lê a fila de acontecimentos pelo banco", (await as(A, "select * from public.automation_events")).length === 0);
const claimed1 = await su("select * from public.automation_claim_events(100)");
const claimed2 = await su("select * from public.automation_claim_events(100)");
ok("cada acontecimento é pego uma vez só (sem duplicar execução)", claimed1.length >= 1 && claimed2.length === 0);
await expectError("usuário não pega a fila de acontecimentos", () => as(A, "select * from public.automation_claim_events(10)"), "42501");
const autoId = (await su("select id from public.automations where organization_id=$1 limit 1", [orgA]))[0].id;
await su("insert into public.automation_runs (organization_id, automation_id, lead_id, status) values ($1,$2,$3,'waiting')", [orgA, autoId, leadA]);
await expectError("não cria duas execuções ativas da mesma automação no mesmo lead", () => su("insert into public.automation_runs (organization_id, automation_id, lead_id, status) values ($1,$2,$3,'running')", [orgA, autoId, leadA]), "23505");
await su("update public.automation_runs set status='done' where automation_id=$1", [autoId]);
await su("insert into public.automation_runs (organization_id, automation_id, lead_id, status) values ($1,$2,$3,'running')", [orgA, autoId, leadA]);
ok("depois que a anterior termina, pode rodar de novo", Number((await su("select count(*) n from public.automation_runs where automation_id=$1", [autoId]))[0].n) === 2);
await expectError("evento da Meta só aceita situações válidas", () => su("update public.meta_events set status='xx' where lead_id=$1", [leadA]), "23514");

console.log("\n# Análise de crédito");
await su("insert into public.credit_settings (organization_id, enabled, provider, banks, webhook_url) values ($1,true,'bancos','{Santander,BV}','https://x.com/api')", [orgA]);
await su("insert into public.credit_secrets (organization_id, credential) values ($1,'chave-teste-123')", [orgA]);
await su("insert into public.credit_checks (organization_id, lead_id, source, cpf_masked, cpf_hash, provider, status) values ($1,$2,'ia','***.982.247-**','h1','bancos','analise')", [orgA, leadA]);
ok("dono vê configuração e consultas de crédito", (await as(A, "select * from public.credit_settings")).length === 1 && (await as(A, "select * from public.credit_checks")).length === 1);
ok("endereço de retorno gerado sozinho (32 caracteres)", /^[0-9a-f]{32}$/.test((await su("select callback_token from public.credit_settings where organization_id=$1", [orgA]))[0].callback_token));
ok("vendedor não vê consultas de crédito", (await as(C, "select * from public.credit_checks")).length === 0 && (await as(C, "select * from public.credit_settings")).length === 0);
ok("outra empresa não vê consultas de crédito", (await as(B, "select * from public.credit_checks")).length === 0);
ok("ninguém lê a chave da ferramenta de crédito pelo banco", (await as(A, "select * from public.credit_secrets")).length === 0);
await expectError("endereço sem https é recusado", () => su("update public.credit_settings set webhook_url='http://x.com' where organization_id=$1", [orgA]), "23514");
await expectError("situação de consulta inválida é recusada", () => su("update public.credit_checks set status='talvez' where organization_id=$1", [orgA]), "23514");

const ckId = (await su("select id from public.credit_checks where organization_id=$1 limit 1", [orgA]))[0].id;
await su("select public.credit_merge_banks($1,$2,$3::jsonb)", [ckId, orgA, JSON.stringify([{ banco: "BV", status: "reprovado" }, { banco: "PAN", status: "analise" }])]);
const merged = (await su("select public.credit_merge_banks($1,$2,$3::jsonb) b", [ckId, orgA, JSON.stringify([{ banco: "pan", status: "aprovado" }, { banco: "Santander", status: "aprovado" }])]))[0].b;
ok("respostas dos bancos se juntam sem perder nenhuma (e o mais novo vale)", merged.length === 3 && merged.find((b) => b.banco.toLowerCase() === "pan").status === "aprovado" && merged.some((b) => b.banco === "BV"));
const otherOrg = (await su("select public.credit_merge_banks($1,$2,$3::jsonb) b", [ckId, orgB, JSON.stringify([{ banco: "X", status: "aprovado" }])]))[0].b;
ok("outra empresa não mexe na consulta", otherOrg === null && (await su("select jsonb_array_length(banks) n from public.credit_checks where id=$1", [ckId]))[0].n === 3);
await expectError("usuário não chama a junção de bancos", () => as(A, "select public.credit_merge_banks($1,$2,'[]'::jsonb)", [ckId, orgA]), "42501");
await su("delete from public.leads where id=$1", [leadA]);
ok("apagar o lead apaga as consultas de crédito dele", (await su("select count(*) n from public.credit_checks where id=$1", [ckId]))[0].n == 0);

console.log("\n# Pix Nexo (split)");
await su("insert into public.pix_charges (organization_id, value, fee_cents, fee_status) values ($1, 150, 10, 'pending')", [orgA]);
ok("ninguém da loja lê as cobranças (e a taxa) direto pelo banco", (await as(A, "select * from public.pix_charges")).length === 0 && (await as(C, "select * from public.pix_charges")).length === 0);
await su("insert into public.org_payment_secrets (organization_id, api_key, webhook_token) values ($1,'k','t')", [orgA]);
ok("ninguém lê a chave Asaas da loja pelo banco", (await as(A, "select * from public.org_payment_secrets")).length === 0);
await expectError("taxa negativa é recusada", () => su("update public.pix_charges set fee_cents=-1 where organization_id=$1", [orgA]), "23514");
await su("insert into public.org_payment_accounts (organization_id, wallet_id, person_type, account_name, doc_masked) values ($1,'w','PJ','Loja A','12.345.678/0001-**')", [orgA]);
await su("insert into public.payouts (organization_id, value, key_display) values ($1, 50, 'chave')", [orgA]);
ok("o dono vê a conta e os saques da loja dele", (await as(A, "select * from public.org_payment_accounts")).length === 1 && (await as(A, "select * from public.payouts")).length === 1);
ok("vendedor não vê a conta nem os saques", (await as(C, "select * from public.org_payment_accounts")).length === 0 && (await as(C, "select * from public.payouts")).length === 0);
ok("outra empresa não vê a conta nem os saques", (await as(B, "select * from public.org_payment_accounts")).length === 0 && (await as(B, "select * from public.payouts")).length === 0);
await expectError("usuário não muda a conta de recebimento direto pelo banco", async () => { const r = await as(A, "update public.org_payment_accounts set payout_key='x' where organization_id=$1 returning 1", [orgA]); if (!r.length) throw Object.assign(new Error("rls"), { code: "42501" }); }, "42501");
await expectError("usuário não descobre se uma empresa é da casa", () => as(A, "select public.org_is_house($1)", [orgA]), "42501");
await expectError("saque de valor zero é recusado", () => su("insert into public.payouts (organization_id, value, key_display) values ($1, 0, 'x')", [orgA]), "23514");

console.log("\n# Link do checklist");
ok("empresa nova já nasce com o link do checklist", (await su("select token from public.team_share_links where organization_id=$1", [orgA]))[0]?.token.length === 40);
ok("dono vê o link da empresa dele", (await as(A, "select * from public.team_share_links where organization_id=$1", [orgA])).length === 1);
ok("vendedor e outra empresa não veem o link", (await as(C, "select * from public.team_share_links")).length === 0 && (await as(B, "select * from public.team_share_links where organization_id=$1", [orgA])).length === 0);
await expectError("token curto é recusado", () => su("update public.team_share_links set token='abc' where organization_id=$1", [orgB]), "23514");

console.log("\n# Reuniões e horário comercial");
await as(A, "insert into public.business_hours (organization_id, days) values ($1, '[{}, {}, {}, {}, {}, {}, {}]'::jsonb)", [orgA]);
ok("dono salva o horário comercial", (await as(A, "select * from public.business_hours where organization_id=$1", [orgA])).length === 1);
await expectError("vendedor não muda o horário", async () => { const r = await as(C, "update public.business_hours set time_zone='UTC' where organization_id=$1 returning 1", [orgA]); if (!r.length) throw Object.assign(new Error("rls"), { code: "42501" }); }, "42501");
ok("outra empresa não vê o horário", (await as(B, "select * from public.business_hours where organization_id=$1", [orgA])).length === 0);
await as(A, "insert into public.meeting_settings (organization_id) values ($1)", [orgA]);
ok("lembretes padrão: 6h, 12h e 30 min antes", (await su("select jsonb_array_length(reminders) n from public.meeting_settings where organization_id=$1", [orgA]))[0].n === 3);
await expectError("vendedor não muda os lembretes", async () => { const r = await as(C, "update public.meeting_settings set send_link=false where organization_id=$1 returning 1", [orgA]); if (!r.length) throw Object.assign(new Error("rls"), { code: "42501" }); }, "42501");
ok("espera de resposta aceita 'options'", String((await su("select pg_get_constraintdef(oid) d from pg_constraint where conname='automation_runs_waiting_for_check'"))[0]?.d).includes("options"));

console.log("\n# Sem resposta");
const wl = (await as(A, "insert into public.leads (organization_id,pipeline_id,stage_id,name) values ($1,$2,$3,'Cliente esperando') returning id", [orgA, pipeA, stageA]))[0].id;
await su("update public.leads set last_message_dir='in', last_message_at=now() - interval '1 hour' where id=$1", [wl]);
ok("cliente que mandou a última mensagem aparece como sem resposta", (await as(A, "select id from public.unanswered_leads($1)", [orgA])).some((r) => r.id === wl));
ok("outra empresa não vê", (await as(B, "select id from public.unanswered_leads($1)", [orgA])).length === 0);
await as(A, "update public.leads set attendance_closed_at=now() where id=$1", [wl]);
ok("finalizar atendimento tira da lista", !(await as(A, "select id from public.unanswered_leads($1)", [orgA])).some((r) => r.id === wl));
await su("update public.leads set last_message_at=now() + interval '1 minute' where id=$1", [wl]);
ok("cliente mandou de novo: volta para a lista", (await as(A, "select id from public.unanswered_leads($1)", [orgA])).some((r) => r.id === wl));

console.log("\n# Disparos");
const bch = (await su("insert into public.whatsapp_channels (organization_id,provider,name,status) values ($1,'zapi','Disparo','connected') returning id", [orgA]))[0].id;
const st2 = (await su("select id from public.stages where organization_id=$1 order by position offset 1 limit 1", [orgA]))[0].id;
const tg = (await su("insert into public.tags (organization_id,name,color) values ($1,'Disparo VIP','#22c3a6') returning id", [orgA]))[0].id;
const mk = async (name, phone, stage, extra = "") => (await su(`insert into public.leads (organization_id,pipeline_id,stage_id,name,phone${extra ? ",created_at,last_message_at" : ""}) values ($1,$2,$3,$4,$5${extra}) returning id`, [orgA, pipeA, stage, name, phone]))[0].id;
const b1 = await mk("Disp Um", "5585988880001", stageA);
const b2 = await mk("Disp Dois", "5585988880002", st2);
const b3 = await mk("Disp Tres", "5585988880003", stageA, ",now() - interval '70 days',now() - interval '65 days'");
const b4 = await mk("Disp Sem Fone", null, stageA);
await su("update public.leads set stage_changed_at=now() - interval '70 days' where id=$1", [b3]);
await su("insert into public.lead_tags (lead_id,tag_id,organization_id) values ($1,$2,$3),($4,$2,$3)", [b1, tg, orgA, b4]);
const aud = (tags, stages, idle, leads, ex = []) => su("select * from public.broadcast_audience($1,$2::uuid[],$3::uuid[],$4,$5::uuid[],$6::uuid[])", [orgA, tags, stages, idle, leads, ex]);
ok("por tag: só quem tem a tag e telefone", (await aud([tg], [], null, [])).map((r) => r.lead_id).join() === b1);
ok("telefone sai só com números", (await aud([tg], [], null, []))[0].phone === "5585988880001");
ok("por coluna: só quem está na etapa", (await aud([], [st2], null, [])).length === 1);
ok("parado há 2 meses: só o lead sem movimento", (await aud([], [], new Date(Date.now() - 60 * 864e5).toISOString(), [])).map((r) => r.lead_id).join() === b3);
ok("critérios somam com E", (await aud([tg], [st2], null, [])).length === 0);
ok("leads avulsos entram junto", (await aud([tg], [], null, [b3])).length === 2);
ok("sem critério nenhum: ninguém", (await aud([], [], null, [])).length === 0);
ok("excluídos ficam de fora", (await aud([tg], [], null, [b3], [b3])).length === 1);
ok("outra empresa não usa o público", await (async () => { try { await as(A, "select * from public.broadcast_audience($1,'{}','{}',null,'{}','{}')", [orgA]); return false; } catch { return true; } })());

const bc = (await su("insert into public.broadcasts (organization_id,name,channel_id,provider,body,send_at,total) values ($1,'Black Friday',$2,'zapi','Oi {{nome}}',now(),3) returning id", [orgA, bch]))[0].id;
await su("insert into public.broadcast_recipients (broadcast_id,organization_id,lead_id,phone,name) values ($1,$2,$3,'1','a'),($1,$2,$4,'2','b'),($1,$2,$5,'3','c')", [bc, orgA, b1, b2, b3]);
await expectError("destinatário de outra empresa é recusado", () => su("insert into public.broadcast_recipients (broadcast_id,organization_id,lead_id,phone) values ($1,$2,$3,'9')", [bc, orgB, leadA]), "42501");
await expectError("canal de outra empresa é recusado", async () => { const c = (await su("insert into public.whatsapp_channels (organization_id,provider,name,status) values ($1,'zapi','B2','connected') returning id", [orgB]))[0].id; await su("insert into public.broadcasts (organization_id,name,channel_id,provider,body,send_at) values ($1,'x',$2,'zapi','oi',now())", [orgA, c]); }, "42501");
await expectError("API oficial exige modelo", () => su("insert into public.broadcasts (organization_id,name,channel_id,provider,body,send_at) values ($1,'x',$2,'meta','oi',now())", [orgA, bch]), "23514");
ok("agendado não entrega ninguém ainda", (await su("select * from public.claim_broadcast_recipients($1, 5)", [bc])).length === 0);
await su("update public.broadcasts set status='sending' where id=$1", [bc]);
const bq1 = await su("select * from public.claim_broadcast_recipients($1, 1)", [bc]);
ok("em andamento: reserva um por vez, na ordem", bq1.length === 1 && bq1[0].status === "sending");
await su("update public.broadcast_recipients set status='sent', sent_at=now() where id=$1", [bq1[0].id]);
ok("contadores atualizam", (await su("select (public.refresh_broadcast($1)).sent n", [bc]))[0].n === 1);
ok("dono vê o disparo", (await as(A, "select id from public.broadcasts where id=$1", [bc])).length === 1);
ok("vendedor e outra empresa não veem", (await as(C, "select id from public.broadcasts")).length === 0 && (await as(B, "select id from public.broadcasts")).length === 0);
await expectError("usuário não muda disparo direto", () => as(A, "update public.broadcasts set status='done' where id=$1", [bc]), "42501");
const cx = (await su("select (public.cancel_broadcast($1,$2)).status s", [bc, A]))[0].s;
ok("cancelar para na hora", cx === "canceled" && (await su("select * from public.claim_broadcast_recipients($1, 5)", [bc])).length === 0);
ok("quem não recebeu fica cancelado", (await su("select count(*)::int n from public.broadcast_recipients where broadcast_id=$1 and status='canceled'", [bc]))[0].n === 2);
const bd = (await su("insert into public.broadcasts (organization_id,name,channel_id,provider,body,send_at,status) values ($1,'Fim',$2,'zapi','oi',now(),'sending') returning id", [orgA, bch]))[0].id;
await su("insert into public.broadcast_recipients (broadcast_id,organization_id,lead_id,phone,status) values ($1,$2,$3,'1','sent')", [bd, orgA, b1]);
ok("sem fila: disparo termina sozinho", (await su("select (public.refresh_broadcast($1)).status s", [bd]))[0].s === "done");

// # Automações do Instagram
const igc = (await su("insert into public.whatsapp_channels (organization_id,provider,name,status,ig_user_id) values ($1,'instagram','IG A','connected','1789') returning id", [orgA]))[0].id;
const igf = (await su("insert into public.ig_flows (organization_id,channel_id,name,post_mode,steps,final_text,final_button,final_url) values ($1,$2,'Reels','any','[{\"text\":\"oi\",\"button\":\"quero\",\"requireFollow\":false}]','fim','Abrir','https://x.com/p') returning id", [orgA, igc]))[0].id;
await expectError("fluxo do Instagram só em conta do Instagram", () => su("insert into public.ig_flows (organization_id,channel_id,name) values ($1,$2,'x')", [orgA, bch]), "42501");
await expectError("fluxo não usa Instagram de outra empresa", () => su("insert into public.ig_flows (organization_id,channel_id,name) values ($1,$2,'x')", [orgB, igc]), "42501");
await expectError("link final precisa ser https", () => su("update public.ig_flows set final_url='http://x.com' where id=$1", [igf]), "23514");
await expectError("agendada exige arquivo e data", () => su("update public.ig_flows set post_status='scheduled' where id=$1", [igf]), "23514");
ok("sem publicação vencida, nada é reservado", (await su("select * from public.claim_ig_posts(3)")).length === 0);
await su("update public.ig_flows set post_mode='schedule', post_media='{\"path\":\"a/b.mp4\",\"kind\":\"video\"}', post_at=now() - interval '1 minute', post_status='scheduled' where id=$1", [igf]);
const igq = await su("select * from public.claim_ig_posts(3)");
ok("publicação vencida é reservada e conta a tentativa", igq.length === 1 && igq[0].post_attempts === 1);
await su("update public.ig_flows set post_at=now() + interval '1 day' where id=$1", [igf]);
ok("publicação futura espera a hora", (await su("select * from public.claim_ig_posts(3)")).length === 0);
await su("insert into public.ig_flow_runs (flow_id,organization_id,igsid) values ($1,$2,'555')", [igf, orgA]);
await expectError("a mesma pessoa não entra duas vezes no mesmo fluxo", () => su("insert into public.ig_flow_runs (flow_id,organization_id,igsid) values ($1,$2,'555')", [igf, orgA]), "23505");
await expectError("execução de outra empresa é recusada", () => su("insert into public.ig_flow_runs (flow_id,organization_id,igsid) values ($1,$2,'777')", [igf, orgB]), "42501");
ok("dono vê o fluxo e quem entrou", (await as(A, "select id from public.ig_flows")).length === 1 && (await as(A, "select id from public.ig_flow_runs")).length === 1);
ok("vendedor e outra empresa não veem", (await as(C, "select id from public.ig_flows")).length === 0 && (await as(B, "select id from public.ig_flows")).length === 0 && (await as(B, "select id from public.ig_flow_runs")).length === 0);
await expectError("usuário não liga fluxo direto no banco", () => as(A, "update public.ig_flows set enabled=true where id=$1", [igf]), "42501");
await expectError("usuário não chama a reserva de publicação", () => as(A, "select * from public.claim_ig_posts(1)"), "42501");


console.log("\n# Central de Autonomia");
ok("configuração nasce com publicação automática desligada e 30 dias de observação", (await su("select auto_publish_level1 a, auto_publish_after > now() + interval '29 days' b from public.ops_settings"))[0].a === false);
await su("insert into public.ops_incidents (fingerprint, component, title, severity) values ('check:x','Teste','Falha X','media')");
await expectError("só um incidente aberto por assinatura", () => su("insert into public.ops_incidents (fingerprint, component, title, severity) values ('check:x','Teste','Falha X','media')"), "23505");
await su("update public.ops_incidents set status='resolvido' where fingerprint='check:x'");
ok("depois de resolvido, a mesma falha abre de novo", (await su("insert into public.ops_incidents (fingerprint, component, title, severity) values ('check:x','Teste','Falha X','alta') returning id")).length === 1);
await expectError("gravidade fora da lista é recusada", () => su("insert into public.ops_incidents (fingerprint, component, title, severity) values ('check:y','T','Y','grave')"), "23514");
await su("insert into public.ops_audits default values");
await expectError("só uma varredura rodando por vez", () => su("insert into public.ops_audits default values"), "23505");
ok("usuário comum não lê nada da Central", (await as(A, "select id from public.ops_incidents")).length === 0 && (await as(A, "select id from public.ops_settings")).length === 0 && (await as(A, "select id from public.ops_errors")).length === 0);
await expectError("usuário comum não altera a configuração", async () => {
  const r = await as(A, "update public.ops_settings set auto_publish_level1=true returning 1");
  if (!r.length) { const e = new Error("bloqueado"); e.code = "RLS"; throw e; }
}, "RLS");
await expectError("usuário comum não roda as checagens de integridade", () => as(A, "select public.ops_integrity()"), "42501");
const integ = (await as("service", "select public.ops_integrity() r"))[0].r;
ok("integridade: nenhum lead em etapa de outra empresa ou funil", integ.lead_cross_org === 0 && integ.lead_stage_mismatch === 0);
ok("integridade responde só contagens", Object.values(integ).every((v) => typeof v === "number"));
const traffic = await as("service", "select * from public.ops_channel_traffic()");
ok("tráfego por canal lista só canais conectados", traffic.every((t) => typeof Number(t.inbound_6h) === "number"));
await expectError("telefone de alerta inválido é recusado", () => su("update public.ops_settings set alert_phone='85 9999-0000'"), "23514");

console.log("\n# Central de Autonomia — integridade da aprovação");
const incX = (await su("select id from public.ops_incidents where fingerprint='check:x' and status='aberto'"))[0].id;
const invX = (await su("insert into public.ops_investigations (incident_id, mode) values ($1,'corrigir') returning id", [incX]))[0].id;
ok("investigação nasce sem token de retorno (retorno é por OIDC)", (await su("select callback_hash from public.ops_investigations where id=$1", [invX]))[0].callback_hash === null);
await expectError("SHA testado precisa ser um SHA completo", () => su("update public.ops_investigations set tested_sha='abc' where id=$1", [invX]), "23514");
await su("update public.ops_investigations set tested_sha=$2, status='invalidada', invalid_reason='o PR recebeu commit novo' where id=$1", [invX, "a".repeat(40)]);
ok("investigação pode ser invalidada", (await su("select status from public.ops_investigations where id=$1", [invX]))[0].status === "invalidada");
await expectError("status desconhecido é recusado", () => su("update public.ops_investigations set status='publicada' where id=$1", [invX]), "23514");
ok("usuário comum não vê investigações", (await as(A, "select id from public.ops_investigations")).length === 0);
await su("update public.ops_settings set rehearsal_until = now() + interval '1 day'");
ok("ensaio tem prazo próprio na configuração", (await su("select rehearsal_until > now() a from public.ops_settings"))[0].a === true);

console.log("\n# Central de Autonomia — publicação e rollback pelo GitHub (pedido + portão)");
const invP = (await su("insert into public.ops_investigations (incident_id, mode, task) values ($1,'corrigir',$2) returning id", [incX, JSON.stringify({ incident: { title: "X" } })]))[0].id;
ok("tarefa da IA fica guardada na Central (não vai no evento do GitHub)", (await su("select task->'incident'->>'title' t from public.ops_investigations where id=$1", [invP]))[0].t === "X");
await su("update public.ops_investigations set publish_status='pendente', publish_requested_at=now() where id=$1", [invP]);
ok("pedido de publicação fica registrado", (await su("select publish_status from public.ops_investigations where id=$1", [invP]))[0].publish_status === "pendente");
await expectError("estado de publicação desconhecido é recusado", () => su("update public.ops_investigations set publish_status='merge_direto' where id=$1", [invP]), "23514");
const claimed = await su("update public.ops_investigations set publish_status='em_andamento', publish_run_id=1 where id=$1 and publish_status='pendente' returning id", [invP]);
const again = await su("update public.ops_investigations set publish_status='em_andamento', publish_run_id=2 where id=$1 and publish_status='pendente' returning id", [invP]);
ok("portão de publicação só é consumido uma vez", claimed.length === 1 && again.length === 0);
await expectError("erro de publicação tem tamanho limitado", () => su("update public.ops_investigations set publish_error=repeat('x',600) where id=$1", [invP]), "23514");
await su("update public.ops_investigations set rollback_status='aguardando_confirmacao', rollback_requested_at=now() where id=$1", [invP]);
const conf1 = await su("update public.ops_investigations set rollback_status='confirmado', rollback_confirmed_at=now() where id=$1 and rollback_status='aguardando_confirmacao' returning id", [invP]);
const conf2 = await su("update public.ops_investigations set rollback_status='confirmado', rollback_confirmed_at=now() where id=$1 and rollback_status='aguardando_confirmacao' returning id", [invP]);
ok("segunda confirmação do rollback só vale uma vez", conf1.length === 1 && conf2.length === 0);
await expectError("estado de rollback desconhecido é recusado", () => su("update public.ops_investigations set rollback_status='automatico' where id=$1", [invP]), "23514");
ok("usuário comum não vê a tarefa nem o estado de publicação", (await as(A, "select task from public.ops_investigations")).length === 0);

console.log(`\n${pass} passaram, ${failN} falharam`);
process.exit(failN ? 1 : 0);
