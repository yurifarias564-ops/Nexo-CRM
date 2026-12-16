-- Central de Autonomia: monitoramento, incidentes, varredura de 5h, investigações,
-- memória técnica e trilha de auditoria. Só o servidor (service role) lê e escreve:
-- nenhuma política para usuários — a tela passa pelas rotas /api/ops/* (dono da plataforma).

create table public.ops_settings (
  id boolean primary key default true check (id),
  enabled boolean not null default true,
  alert_phone text check (alert_phone is null or alert_phone ~ '^[0-9]{10,15}$'),
  alert_channel_id uuid references public.whatsapp_channels (id) on delete set null,
  -- Nível 1 publica sozinho? (começa desligado; a tela só deixa ligar depois de auto_publish_after)
  auto_publish_level1 boolean not null default false,
  auto_publish_after timestamptz not null default (now() + interval '30 days'),
  max_investigations_per_day integer not null default 3 check (max_investigations_per_day between 0 and 20),
  updated_by uuid references auth.users (id) on delete set null,
  updated_at timestamptz not null default now()
);
insert into public.ops_settings (id) values (true) on conflict do nothing;

-- Erros capturados no código (sem dados de cliente: texto passa por limpeza antes de gravar)
create table public.ops_errors (
  id bigint generated always as identity primary key,
  at timestamptz not null default now(),
  source text not null check (char_length(source) <= 80),
  fingerprint text not null check (char_length(fingerprint) <= 64),
  message text not null check (char_length(message) <= 1000),
  stack text check (stack is null or char_length(stack) <= 4000),
  context jsonb not null default '{}'::jsonb,
  synthetic boolean not null default false
);
create index ops_errors_at_idx on public.ops_errors (at desc);
create index ops_errors_fp_idx on public.ops_errors (fingerprint, at desc);

-- Resultado de cada checagem (histórico curto, limpo pela varredura)
create table public.ops_checks (
  id bigint generated always as identity primary key,
  ran_at timestamptz not null default now(),
  check_key text not null check (char_length(check_key) <= 80),
  component text not null check (char_length(component) <= 60),
  status text not null check (status in ('ok', 'warn', 'fail')),
  value numeric,
  detail text check (detail is null or char_length(detail) <= 1000),
  ms integer
);
create index ops_checks_key_idx on public.ops_checks (check_key, ran_at desc);
create index ops_checks_ran_idx on public.ops_checks (ran_at desc);

-- Incidentes: um aberto por assinatura (fingerprint)
create table public.ops_incidents (
  id uuid primary key default gen_random_uuid(),
  fingerprint text not null check (char_length(fingerprint) <= 120),
  component text not null check (char_length(component) <= 60),
  check_key text check (check_key is null or char_length(check_key) <= 80),
  title text not null check (char_length(title) <= 200),
  message text check (message is null or char_length(message) <= 2000),
  severity text not null check (severity in ('baixa', 'media', 'alta', 'critica')),
  level smallint not null default 2 check (level between 1 and 3),
  status text not null default 'aberto' check (status in ('aberto', 'investigando', 'aguardando_aprovacao', 'corrigido', 'resolvido', 'ignorado')),
  synthetic boolean not null default false,
  occurrences integer not null default 1,
  ok_streak integer not null default 0,
  reopened integer not null default 0,
  first_seen timestamptz not null default now(),
  last_seen timestamptz not null default now(),
  resolved_at timestamptz,
  last_alert_at timestamptz,
  solution_id uuid
);
create unique index ops_incidents_open_fp on public.ops_incidents (fingerprint) where status not in ('resolvido', 'ignorado');
create index ops_incidents_status_idx on public.ops_incidents (status, last_seen desc);

-- Varredura profunda (a cada 5 horas), retomável por etapa
create table public.ops_audits (
  id uuid primary key default gen_random_uuid(),
  started_at timestamptz not null default now(),
  heartbeat_at timestamptz not null default now(),
  finished_at timestamptz,
  status text not null default 'rodando' check (status in ('rodando', 'concluida', 'falhou')),
  step smallint not null default 0,
  report jsonb not null default '{}'::jsonb,
  error text check (error is null or char_length(error) <= 1000)
);
create unique index ops_audits_one_running on public.ops_audits ((true)) where status = 'rodando';

-- Memória de soluções (só conta como validada com testes aprovados pelo workflow, não pela palavra da IA)
create table public.ops_solutions (
  id uuid primary key default gen_random_uuid(),
  fingerprint text not null check (char_length(fingerprint) <= 120),
  component text not null check (char_length(component) <= 60),
  error_message text check (error_message is null or char_length(error_message) <= 1000),
  root_cause text check (root_cause is null or char_length(root_cause) <= 4000),
  files text[] not null default '{}',
  fix_summary text check (fix_summary is null or char_length(fix_summary) <= 4000),
  code_version text check (code_version is null or char_length(code_version) <= 64),
  tests_run text check (tests_run is null or char_length(tests_run) <= 2000),
  tests_ok boolean,
  status text not null default 'nao_validada' check (status in ('nao_validada', 'validada', 'em_producao', 'rejeitada', 'revertida')),
  recurrence_risk text check (recurrence_risk is null or char_length(recurrence_risk) <= 1000),
  prevention text check (prevention is null or char_length(prevention) <= 2000),
  monitor_rule text check (monitor_rule is null or char_length(monitor_rule) <= 1000),
  pr_url text,
  created_at timestamptz not null default now(),
  validated_at timestamptz
);
create index ops_solutions_fp_idx on public.ops_solutions (fingerprint, created_at desc);
alter table public.ops_incidents add constraint ops_incidents_solution_fk foreign key (solution_id) references public.ops_solutions (id) on delete set null;

-- Investigações/correções feitas no GitHub Actions
create table public.ops_investigations (
  id uuid primary key default gen_random_uuid(),
  incident_id uuid not null references public.ops_incidents (id) on delete cascade,
  mode text not null check (mode in ('corrigir', 'diagnosticar')),
  status text not null default 'na_fila' check (status in ('na_fila', 'rodando', 'concluida', 'falhou', 'expirada')),
  -- token de uso único para o retorno do GitHub (guardado só o hash)
  callback_hash text not null,
  callback_expires_at timestamptz not null,
  created_at timestamptz not null default now(),
  finished_at timestamptz,
  root_cause text check (root_cause is null or char_length(root_cause) <= 4000),
  plan text check (plan is null or char_length(plan) <= 4000),
  files text[] not null default '{}',
  level smallint check (level between 1 and 3),
  level_reason text,
  branch text,
  pr_number integer,
  pr_url text,
  commit_sha text,
  merged_sha text,
  tests_ok boolean,
  tests_output text check (tests_output is null or char_length(tests_output) <= 8000),
  run_url text,
  tokens_in integer,
  tokens_out integer,
  cost_usd numeric(10, 4),
  used_solution_id uuid references public.ops_solutions (id) on delete set null,
  solution_id uuid references public.ops_solutions (id) on delete set null,
  decision text check (decision in ('aprovada', 'rejeitada', 'revertida')),
  decided_by uuid references auth.users (id) on delete set null,
  decided_at timestamptz
);
create index ops_investigations_incident_idx on public.ops_investigations (incident_id, created_at desc);
create index ops_investigations_created_idx on public.ops_investigations (created_at desc);

-- Trilha de auditoria de tudo que o sistema ou o dono fez
create table public.ops_actions (
  id bigint generated always as identity primary key,
  at timestamptz not null default now(),
  actor_id uuid references auth.users (id) on delete set null,
  action text not null check (char_length(action) <= 80),
  incident_id uuid references public.ops_incidents (id) on delete set null,
  investigation_id uuid references public.ops_investigations (id) on delete set null,
  details jsonb not null default '{}'::jsonb
);
create index ops_actions_at_idx on public.ops_actions (at desc);

alter table public.ops_settings enable row level security;
alter table public.ops_errors enable row level security;
alter table public.ops_checks enable row level security;
alter table public.ops_incidents enable row level security;
alter table public.ops_audits enable row level security;
alter table public.ops_solutions enable row level security;
alter table public.ops_investigations enable row level security;
alter table public.ops_actions enable row level security;

-- Checagens de integridade (só contagens: nenhum dado de cliente sai daqui)
create or replace function public.ops_integrity()
returns jsonb language sql stable security definer set search_path = '' as $$
  select jsonb_build_object(
    'lead_stage_mismatch', (select count(*) from public.leads l join public.stages s on s.id = l.stage_id where s.pipeline_id <> l.pipeline_id),
    'lead_cross_org', (select count(*) from public.leads l join public.stages s on s.id = l.stage_id where s.organization_id <> l.organization_id),
    'conv_cross_org', (select count(*) from public.conversations c join public.leads l on l.id = c.lead_id where l.organization_id <> c.organization_id),
    'unassigned_recent', (
      select count(*) from public.leads l
      where l.created_at between now() - interval '2 hours' and now() - interval '10 minutes' and l.assigned_to is null
        and l.organization_id in (
          select p.organization_id from public.leads p
          where p.created_at between now() - interval '7 days' and now() - interval '2 hours'
          group by p.organization_id having count(*) >= 10 and count(p.assigned_to)::numeric / count(*) >= 0.8))
  );
$$;
revoke execute on function public.ops_integrity() from public, anon, authenticated;
grant execute on function public.ops_integrity() to service_role;

-- Tráfego de mensagens por canal: últimas 6 h contra a média de 6 h dos últimos 7 dias
create or replace function public.ops_channel_traffic()
returns table (channel_id uuid, name text, provider text, inbound_6h bigint, outbound_6h bigint, inbound_avg_6h numeric)
language sql stable security definer set search_path = '' as $$
  select c.id, c.name, c.provider::text,
    (select count(*) from public.messages m where m.channel_id = c.id and m.direction = 'in' and m.sent_at > now() - interval '6 hours'),
    (select count(*) from public.messages m where m.channel_id = c.id and m.direction = 'out' and m.sent_at > now() - interval '6 hours'),
    round((select count(*) from public.messages m where m.channel_id = c.id and m.direction = 'in' and m.sent_at between now() - interval '7 days' and now() - interval '6 hours')::numeric / 27, 1)
  from public.whatsapp_channels c where c.status = 'connected';
$$;
revoke execute on function public.ops_channel_traffic() from public, anon, authenticated;
grant execute on function public.ops_channel_traffic() to service_role;
