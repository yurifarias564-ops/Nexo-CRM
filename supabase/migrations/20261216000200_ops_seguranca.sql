-- Central de Autonomia — endurecimento de segurança:
-- retorno do GitHub por OIDC (sem token no payload), SHA testado registrado, aprovação
-- invalidada se o PR mudar, rollback por PR e ensaio controlado.
--
-- Só ACRESCENTA: nenhuma coluna removida, nenhum dado alterado. Idempotente (pode ser rodada de novo
-- se parar no meio). Compatível com o código atual da main, que continua gravando callback_hash.
-- Reversão: supabase/rollback/20261216000200_ops_seguranca_down.sql (não é migração; uso manual).

-- Tabelas pequenas, mas o ALTER pega trava exclusiva: se um cron estiver segurando a tabela,
-- falha em 5 s em vez de enfileirar todo mundo atrás.
set lock_timeout = '5s';

alter table public.ops_investigations drop constraint if exists ops_investigations_status_check;
alter table public.ops_investigations add constraint ops_investigations_status_check
  check (status in ('na_fila', 'rodando', 'concluida', 'falhou', 'expirada', 'invalidada'));

-- O token de retorno por investigação deixa de existir (o GitHub assina o retorno via OIDC)
alter table public.ops_investigations alter column callback_hash drop not null;
alter table public.ops_investigations alter column callback_expires_at drop not null;

alter table public.ops_investigations
  add column if not exists gh_run_id bigint,
  add column if not exists tested_sha text check (tested_sha is null or tested_sha ~ '^[0-9a-f]{40}$'),
  add column if not exists invalid_reason text check (invalid_reason is null or char_length(invalid_reason) <= 500),
  add column if not exists rejected text check (rejected is null or char_length(rejected) <= 500),
  add column if not exists revert_pr_url text,
  add column if not exists revert_sha text check (revert_sha is null or revert_sha ~ '^[0-9a-f]{40}$'),
  add column if not exists ensaio boolean not null default false;

-- Ensaio controlado: enquanto esta data não passar, o monitor roda a checagem da função de ensaio
alter table public.ops_settings add column if not exists rehearsal_until timestamptz;

-- Publicação e rollback por workflow do GitHub: a Central só registra o pedido e dispara o
-- workflow (token só com "Actions"); o workflow pergunta à Central (OIDC) o que fazer.
alter table public.ops_investigations
  add column if not exists task jsonb,
  add column if not exists publish_status text check (publish_status is null or publish_status in ('pendente', 'em_andamento', 'publicada', 'falhou', 'fechar', 'fechando', 'fechada')),
  add column if not exists publish_requested_at timestamptz,
  add column if not exists publish_error text check (publish_error is null or char_length(publish_error) <= 500),
  add column if not exists rollback_status text check (rollback_status is null or rollback_status in ('aguardando_confirmacao', 'confirmado', 'em_andamento', 'concluido', 'falhou', 'cancelado')),
  add column if not exists rollback_requested_at timestamptz,
  add column if not exists rollback_requested_by uuid references auth.users (id) on delete set null,
  add column if not exists rollback_confirmed_at timestamptz,
  add column if not exists rollback_confirmed_by uuid references auth.users (id) on delete set null,
  add column if not exists publish_run_id bigint,
  add column if not exists rollback_run_id bigint;
