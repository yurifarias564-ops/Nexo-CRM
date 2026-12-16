-- Central de Autonomia — endurecimento de segurança:
-- retorno do GitHub por OIDC (sem token no payload), SHA testado registrado, aprovação
-- invalidada se o PR mudar, rollback por PR e ensaio controlado.

alter table public.ops_investigations drop constraint if exists ops_investigations_status_check;
alter table public.ops_investigations add constraint ops_investigations_status_check
  check (status in ('na_fila', 'rodando', 'concluida', 'falhou', 'expirada', 'invalidada'));

-- O token de retorno por investigação deixa de existir (o GitHub assina o retorno via OIDC)
alter table public.ops_investigations alter column callback_hash drop not null;
alter table public.ops_investigations alter column callback_expires_at drop not null;

alter table public.ops_investigations
  add column gh_run_id bigint,
  add column tested_sha text check (tested_sha is null or tested_sha ~ '^[0-9a-f]{40}$'),
  add column invalid_reason text check (invalid_reason is null or char_length(invalid_reason) <= 500),
  add column rejected text check (rejected is null or char_length(rejected) <= 500),
  add column revert_pr_url text,
  add column revert_sha text check (revert_sha is null or revert_sha ~ '^[0-9a-f]{40}$'),
  add column ensaio boolean not null default false;

-- Ensaio controlado: enquanto esta data não passar, o monitor roda a checagem da função de ensaio
alter table public.ops_settings add column rehearsal_until timestamptz;
