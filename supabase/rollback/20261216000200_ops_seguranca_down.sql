-- REVERSÃO MANUAL da migração 20261216000200_ops_seguranca.sql (não é migração: não roda sozinha).
-- Use só se precisar voltar ao código antigo da main DEPOIS de aplicar a migração.
-- Antes: volte o código (revert do merge do PR #1) e confirme que nenhum workflow da Central está rodando.
--
-- Efeitos:
--   * investigações com status 'invalidada' viram 'falhou' (o código antigo não conhece 'invalidada').
--   * linhas sem token de retorno recebem um marcador que NUNCA confere com um token real
--     (o código antigo compara sha256 em hex e 'revogado' não é hex), para voltar o NOT NULL.
--   * as colunas novas (e o que estiver nelas: tarefa, estado de publicação/rollback) são removidas.
-- Roda numa transação: ou tudo, ou nada.

begin;
set local lock_timeout = '5s';

update public.ops_investigations set status = 'falhou' where status = 'invalidada';
alter table public.ops_investigations drop constraint if exists ops_investigations_status_check;
alter table public.ops_investigations add constraint ops_investigations_status_check
  check (status in ('na_fila', 'rodando', 'concluida', 'falhou', 'expirada'));

update public.ops_investigations set callback_hash = 'revogado' where callback_hash is null;
update public.ops_investigations set callback_expires_at = now() where callback_expires_at is null;
alter table public.ops_investigations alter column callback_hash set not null;
alter table public.ops_investigations alter column callback_expires_at set not null;

alter table public.ops_investigations
  drop column if exists gh_run_id,
  drop column if exists tested_sha,
  drop column if exists invalid_reason,
  drop column if exists rejected,
  drop column if exists revert_pr_url,
  drop column if exists revert_sha,
  drop column if exists ensaio,
  drop column if exists task,
  drop column if exists publish_status,
  drop column if exists publish_requested_at,
  drop column if exists publish_error,
  drop column if exists rollback_status,
  drop column if exists rollback_requested_at,
  drop column if exists rollback_requested_by,
  drop column if exists rollback_confirmed_at,
  drop column if exists rollback_confirmed_by,
  drop column if exists publish_run_id,
  drop column if exists rollback_run_id;

alter table public.ops_settings drop column if exists rehearsal_until;

commit;
