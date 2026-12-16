-- @supabase-only  (pg_cron, pg_net e Vault não existem no Postgres de teste)
-- Monitor a cada 5 minutos, varredura profunda a cada 5 horas, e uma função que lê
-- a saúde real dos crons (pg_cron "succeeded" só quer dizer que o HTTP foi enfileirado).

create or replace function public.ops_cron_health(p_minutes integer default 15)
returns table (jobname text, runs bigint, failed bigint, last_run timestamptz, http_total bigint, http_bad bigint, http_errors text)
language sql security definer set search_path = '' as $$
  with j as (
    select j.jobname, count(d.*) as runs, count(d.*) filter (where d.status <> 'succeeded') as failed, max(d.start_time) as last_run
    from cron.job j left join cron.job_run_details d on d.jobid = j.jobid and d.start_time > now() - make_interval(mins => p_minutes)
    where j.jobname like 'nexo-%' group by j.jobname
  ), h as (
    select count(*) as total,
      count(*) filter (where status_code is null or status_code >= 400) as bad,
      string_agg(distinct coalesce(status_code::text, left(coalesce(error_msg, 'sem resposta'), 60)), ', ')
        filter (where status_code is null or status_code >= 400) as errs
    from net._http_response where created > now() - make_interval(mins => p_minutes)
  )
  select j.jobname, j.runs, j.failed, j.last_run, h.total, h.bad, h.errs from j cross join h;
$$;
revoke execute on function public.ops_cron_health(integer) from public, anon, authenticated;
grant execute on function public.ops_cron_health(integer) to service_role;

create or replace function private.dispatch_ops(p_path text)
returns void language plpgsql security definer set search_path = '' as $$
declare v_url text; v_secret text;
begin
  select decrypted_secret into v_url from vault.decrypted_secrets where name = 'app_url' limit 1;
  select decrypted_secret into v_secret from vault.decrypted_secrets where name = 'cron_secret' limit 1;
  if v_url is null or v_secret is null then return; end if;
  perform net.http_post(
    url := rtrim(v_url, '/') || p_path,
    headers := jsonb_build_object('Authorization', 'Bearer ' || v_secret, 'Content-Type', 'application/json'),
    body := '{}'::jsonb,
    timeout_milliseconds := 120000
  );
end $$;
revoke execute on function private.dispatch_ops(text) from public, anon, authenticated;

select cron.schedule('nexo-ops-monitor', '*/5 * * * *', $$select private.dispatch_ops('/api/cron/ops-monitor')$$);
-- Varredura: 00:17, 05:17, 10:17, 15:17, 20:17 (UTC). O monitor de 5 min retoma se ela parar no meio.
select cron.schedule('nexo-ops-audit', '17 */5 * * *', $$select private.dispatch_ops('/api/cron/ops-audit')$$);
