-- @supabase-only  (pg_cron, pg_net e Vault não existem no Postgres de teste)
-- A cada minuto o banco chama /api/cron/ai-reader, mas SÓ quando existe conversa
-- com leitura vencida (30 min sem mensagem nova, por padrão). Sem custo quando não há.

create or replace function private.dispatch_ai_reader()
returns void language plpgsql security definer set search_path = '' as $$
declare v_url text; v_secret text;
begin
  if not exists (select 1 from public.conversations where reader_due_at is not null and reader_due_at <= now()) then
    return;
  end if;
  select decrypted_secret into v_url from vault.decrypted_secrets where name = 'app_url' limit 1;
  select decrypted_secret into v_secret from vault.decrypted_secrets where name = 'cron_secret' limit 1;
  if v_url is null or v_secret is null then return; end if;
  perform net.http_post(
    url := rtrim(v_url, '/') || '/api/cron/ai-reader',
    headers := jsonb_build_object('Authorization', 'Bearer ' || v_secret, 'Content-Type', 'application/json'),
    body := '{}'::jsonb,
    timeout_milliseconds := 60000
  );
end $$;
revoke execute on function private.dispatch_ai_reader() from public, anon, authenticated;

select cron.schedule('nexo-ai-reader', '* * * * *', 'select private.dispatch_ai_reader()');
