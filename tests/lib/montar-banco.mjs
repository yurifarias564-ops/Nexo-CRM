// Monta um banco NOVO e vazio só com as migrations do repositório, em ordem alfabética,
// incluindo os arquivos @supabase-only. Os recursos que só existem no Supabase (cron, net,
// vault, storage) são simulados com o mínimo necessário para as migrations rodarem:
// nada sai do processo, nenhum dado real e nenhuma credencial são usados.
import { PGlite } from "@electric-sql/pglite";
import { pg_trgm } from "@electric-sql/pglite/contrib/pg_trgm";
import { unaccent } from "@electric-sql/pglite/contrib/unaccent";
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";

export const PREPARO_SUPABASE = `
  -- Papéis valem para o servidor inteiro num PostgreSQL de verdade: só cria se ainda não existirem
  do $$ begin
    if not exists (select 1 from pg_roles where rolname = 'anon') then create role anon nologin; end if;
    if not exists (select 1 from pg_roles where rolname = 'authenticated') then create role authenticated nologin; end if;
    if not exists (select 1 from pg_roles where rolname = 'service_role') then create role service_role nologin bypassrls; end if;
  end $$;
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

  -- Simulações mínimas (só a forma; nunca executam nada de verdade)
  create schema cron;
  create table cron.job (jobid bigserial primary key, jobname text unique, schedule text, command text, active boolean default true);
  create table cron.job_run_details (runid bigserial primary key, jobid bigint, status text, return_message text, start_time timestamptz, end_time timestamptz);
  create function cron.schedule(p_name text, p_schedule text, p_command text) returns bigint language sql as $$
    insert into cron.job (jobname, schedule, command) values (p_name, p_schedule, p_command)
    on conflict (jobname) do update set schedule = excluded.schedule, command = excluded.command returning jobid $$;
  create function cron.unschedule(p_name text) returns boolean language sql as $$ delete from cron.job where jobname = p_name returning true $$;
  create schema net;
  create table net._http_response (id bigint, status_code int, content text, error_msg text, timed_out boolean, created timestamptz default now());
  create function net.http_post(url text, body jsonb default '{}'::jsonb, params jsonb default '{}'::jsonb, headers jsonb default '{}'::jsonb, timeout_milliseconds int default 5000)
    returns bigint language sql as $$ select 0::bigint $$;
  create schema vault;
  create table vault.secrets (id uuid primary key default gen_random_uuid(), name text unique, secret text, description text);
  create view vault.decrypted_secrets as select id, name, secret as decrypted_secret, description from vault.secrets;
  create function vault.create_secret(new_secret text, new_name text default null, new_description text default '') returns uuid language sql as $$
    insert into vault.secrets (name, secret, description) values (new_name, new_secret, new_description) returning id $$;
  create function vault.update_secret(secret_id uuid, new_secret text default null, new_name text default null, new_description text default null) returns void language sql as $$
    update vault.secrets set secret = coalesce(new_secret, secret), name = coalesce(new_name, name) where id = secret_id $$;
  create schema storage;
  create table storage.buckets (id text primary key, name text not null, public boolean default false, file_size_limit bigint, allowed_mime_types text[], owner uuid, created_at timestamptz default now());
  create table storage.objects (id uuid primary key default gen_random_uuid(), bucket_id text references storage.buckets(id), name text, owner uuid, metadata jsonb, created_at timestamptz default now());
  alter table storage.objects enable row level security;
  create function storage.foldername(name text) returns text[] language sql immutable as $$ select (string_to_array(name, '/'))[1:array_length(string_to_array(name, '/'), 1) - 1] $$;
`;

// Extensões que o Supabase já traz prontas e que o banco de teste não tem: a linha é ignorada
// (as simulações acima fazem o papel delas). Qualquer outra diferença faz o teste falhar.
const EXTENSOES_SIMULADAS = /^\s*create extension if not exists (pg_net|pg_cron)\b[^;]*;\s*$/gim;

export function listarMigrations(dir) {
  return readdirSync(dir).filter((f) => f.endsWith(".sql")).sort();
}

export function lerMigration(dir, f) {
  return readFileSync(join(dir, f), "utf8").replace(EXTENSOES_SIMULADAS, "-- (extensão simulada no teste)");
}

/** Aplica uma lista de migrations, em ordem, num banco já aberto. */
export async function aplicarMigrations(db, dir, arquivos, { log = () => {} } = {}) {
  for (const f of arquivos) {
    try {
      await db.exec(lerMigration(dir, f));
    } catch (e) {
      const err = new Error(`migration falhou: ${f}: ${e.message}`);
      err.arquivo = f;
      throw err;
    }
    log(f);
  }
  return arquivos;
}

/**
 * Banco novo e vazio + migrations do diretório em ordem alfabética.
 * ignorar: arquivos que ficam de fora (ex.: migrations pendentes, para montar o esquema-base igual à produção).
 */
export async function montarBanco(dir, { log = () => {}, ignorar = [] } = {}) {
  const db = new PGlite({ extensions: { pg_trgm, unaccent } });
  await db.exec(PREPARO_SUPABASE);
  const fora = new Set(ignorar);
  const aplicadas = await aplicarMigrations(db, dir, listarMigrations(dir).filter((f) => !fora.has(f)), { log });
  return { db, aplicadas };
}
