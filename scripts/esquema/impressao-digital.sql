-- Impressão digital do esquema do app (schemas public e private), só leitura.
-- Uma linha por objeto: tipo, nome e hash da definição. Não lê nenhum dado das tabelas.
-- Usada para comparar a produção com um banco montado só pelas migrations do repositório.
with
tab as (
  select c.oid, n.nspname s, c.relname t from pg_class c join pg_namespace n on n.oid = c.relnamespace
  where n.nspname in ('public','private') and c.relkind in ('r','p','v','m')
),
obj as (
  select 'tabela' tipo, s||'.'||t nome, md5((select relkind::text||relrowsecurity::text||relforcerowsecurity::text from pg_class where oid = tab.oid)) h from tab
  union all
  select 'coluna', tab.s||'.'||tab.t||'.'||a.attname,
         md5(format_type(a.atttypid, a.atttypmod)||'|'||a.attnotnull::text||'|'||coalesce(pg_get_expr(d.adbin, d.adrelid),'')||'|'||a.attidentity::text||a.attgenerated::text)
    from tab join pg_attribute a on a.attrelid = tab.oid and a.attnum > 0 and not a.attisdropped
    left join pg_attrdef d on d.adrelid = a.attrelid and d.adnum = a.attnum
  union all
  select 'restricao', tab.s||'.'||tab.t||'.'||co.conname, md5(pg_get_constraintdef(co.oid))
    from tab join pg_constraint co on co.conrelid = tab.oid and co.contype <> 'n'  -- PG 18 grava NOT NULL como restrição; o PG 17 não
  union all
  select 'indice', tab.s||'.'||i.relname, md5(replace(pg_get_indexdef(i.oid), 'extensions.', ''))  -- prefixo depende do search_path da sessão
    from tab join pg_index x on x.indrelid = tab.oid join pg_class i on i.oid = x.indexrelid
  union all
  select 'politica', p.schemaname||'.'||p.tablename||'.'||p.policyname,
         md5(p.permissive||'|'||p.cmd||'|'||array_to_string(array(select unnest(p.roles) order by 1), ',')||'|'||coalesce(p.qual,'')||'|'||coalesce(p.with_check,''))
    from pg_policies p where p.schemaname in ('public','private')
  union all
  select 'gatilho', tab.s||'.'||tab.t||'.'||tg.tgname, md5(pg_get_triggerdef(tg.oid))
    from tab join pg_trigger tg on tg.tgrelid = tab.oid and not tg.tgisinternal
  union all
  select 'funcao', n.nspname||'.'||p.proname||'('||pg_get_function_identity_arguments(p.oid)||')',
         -- argumentos com valores padrão, retorno, linguagem, SECURITY DEFINER, volatilidade, paralelismo,
         -- STRICT, LEAKPROOF, custo, linhas estimadas, proprietário, search_path e corpo.
         -- Do corpo saem só LINHAS INTEIRAS de comentário (um "--" dentro de texto continua contando).
         md5(pg_get_function_arguments(p.oid)||'|'||pg_get_function_result(p.oid)||'|'||l.lanname||'|'||p.prosecdef::text||'|'||p.provolatile::text
             ||'|'||p.proparallel::text||'|'||p.proretset::text||'|'||p.proisstrict::text||'|'||p.proleakproof::text||'|'||p.procost::text||'|'||p.prorows::text
             ||'|'||pg_get_userbyid(p.proowner)||'|'||coalesce(array_to_string(p.proconfig, ','),'')
             ||'|'||btrim(regexp_replace(regexp_replace(p.prosrc, '(^|\n)[ \t]*--[^\n]*', '\1', 'g'), '\s+', ' ', 'g')))
    from pg_proc p join pg_namespace n on n.oid = p.pronamespace join pg_language l on l.oid = p.prolang
    where n.nspname in ('public','private') and p.prokind in ('f','p')
      and not exists (select 1 from pg_depend dp where dp.objid = p.oid and dp.deptype = 'e')
  union all
  select 'tipo', n.nspname||'.'||t.typname, md5(coalesce((select string_agg(e.enumlabel, ',' order by e.enumsortorder) from pg_enum e where e.enumtypid = t.oid), t.typtype::text))
    from pg_type t join pg_namespace n on n.oid = t.typnamespace
    where n.nspname in ('public','private') and t.typtype in ('e','d')
  union all
  select 'grant_tabela', tab.s||'.'||tab.t||'@'||r.rolname,
         md5(concat_ws(',', case when has_table_privilege(r.oid, tab.oid, 'SELECT') then 'S' end, case when has_table_privilege(r.oid, tab.oid, 'INSERT') then 'I' end,
                       case when has_table_privilege(r.oid, tab.oid, 'UPDATE') then 'U' end, case when has_table_privilege(r.oid, tab.oid, 'DELETE') then 'D' end))
    from tab cross join pg_roles r where r.rolname in ('anon','authenticated')
  union all
  select 'grant_funcao', n.nspname||'.'||p.proname||'('||pg_get_function_identity_arguments(p.oid)||')@'||r.rolname, md5(has_function_privilege(r.oid, p.oid, 'EXECUTE')::text)
    from pg_proc p join pg_namespace n on n.oid = p.pronamespace cross join pg_roles r
    where n.nspname in ('public','private') and p.prokind in ('f','p') and r.rolname in ('anon','authenticated')
      and not exists (select 1 from pg_depend dp where dp.objid = p.oid and dp.deptype = 'e')
  union all
  select 'realtime', pt.schemaname||'.'||pt.tablename, md5('pub') from pg_publication_tables pt where pt.pubname = 'supabase_realtime'
  union all
  select 'bucket', b.id, md5(b.public::text||'|'||coalesce(b.file_size_limit::text,'')||'|'||coalesce(array_to_string(b.allowed_mime_types, ';'),'')) from storage.buckets b
  union all
  select 'cron', j.jobname, md5(j.schedule||'|'||j.command) from cron.job j
)
select tipo, nome, left(h, 12) h from obj order by tipo, nome;
