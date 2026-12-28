-- Memória persistente do Nexo (fase 1): memória corretiva e memória de evolução.
--
-- Serviço compartilhado, independente do CRM: serve a qualquer sistema, agente ou integração.
-- Dois escopos:
--   * organizacao: memória de uma empresa (organization_id obrigatório). RLS por membro da empresa.
--   * plataforma:  memória do próprio Nexo (organization_id nulo). Sem política para usuários:
--                  só o servidor (service role) lê e escreve.
-- Nenhuma consulta cruza empresas: as políticas, os vínculos e a busca exigem a mesma empresa.
--
-- Regras de confiança (aplicadas no banco, não só no código):
--   * uma correção nasce como proposta, em investigação ou corrigida, nunca validada;
--   * só passa a "validada" com evidência aprovada de teste E de revisão humana ou auditoria
--     independente, as duas da VERSÃO ATUAL do conteúdo (versao_conteudo); sugestão de IA não conta;
--   * a versão do conteúdo só muda quando muda o conteúdo substantivo; cada evidência fica presa,
--     pelo banco, à versão que existia quando foi registrada;
--   * decidir (validar correção, aprovar ou rejeitar evolução, registrar revisão humana ou auditoria)
--     exige usuário autenticado com papel: dono/administrador da empresa ou, na plataforma, conta da
--     casa (private.house_accounts). O servidor (service role) nunca decide sozinho;
--   * evidência automatizada (teste, CI, monitoramento) só entra pelo servidor, com referência;
--     revisão humana não pode vir de quem fez a última alteração do conteúdo;
--   * a busca só apresenta como comprovada a correção validada cuja evidência não foi contestada
--     depois da validação;
--   * evidências e histórico são somente acréscimo: não se alteram nem se apagam;
--   * conteúdo com segredo (token, chave, senha, string de conexão) ou dado pessoal identificável
--     (CPF, CNPJ, e-mail, telefone) é recusado;
--   * memória é dado: nenhuma coluna guarda comando a executar.
--
-- Só ACRESCENTA objetos novos: nenhuma tabela existente é alterada. ops_solutions (memória da
-- Central) continua como está.

-- -----------------------------------------------------------------------------
-- Funções auxiliares (puras)
-- -----------------------------------------------------------------------------

-- Assinatura normalizada de um erro: minúsculas, sem identificadores variáveis (uuid, hex longo,
-- números), espaços colapsados. Duas ocorrências do mesmo erro geram a mesma assinatura.
create or replace function private.memoria_assinatura(t text)
returns text language sql immutable parallel safe set search_path = '' as $$
  select left(btrim(regexp_replace(
    regexp_replace(
      regexp_replace(
        regexp_replace(lower(coalesce(t, '')),
          '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', '<uuid>', 'g'),
        '\m[0-9a-f]{12,}\M', '<hex>', 'g'),
      '[0-9]+', '<n>', 'g'),
    '\s+', ' ', 'g')), 300);
$$;

-- Compara versões ("1.10.2" > "1.9"): partes numéricas, da esquerda para a direita.
-- Retorna -1, 0 ou 1. Texto sem número vale versão vazia.
create or replace function private.memoria_versao_cmp(a text, b text)
returns integer language sql immutable parallel safe set search_path = '' as $$
  with pa as (select coalesce(array_remove(regexp_split_to_array(coalesce(a, ''), '[^0-9]+'), '')::bigint[], '{}') v),
       pb as (select coalesce(array_remove(regexp_split_to_array(coalesce(b, ''), '[^0-9]+'), '')::bigint[], '{}') v)
  select case when pa.v < pb.v then -1 when pa.v > pb.v then 1 else 0 end from pa, pb;
$$;

-- Segredo ou dado pessoal no texto? Retorna o motivo (ou nulo). Lista conservadora: recusa e o
-- chamador remove o trecho; o banco não tenta "limpar" (alteraria a evidência).
create or replace function private.memoria_conteudo_proibido(t text)
returns text language sql immutable parallel safe set search_path = '' as $$
  select case
    when t is null then null
    when t ~ 'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.' then 'token JWT'
    when t ~ '-----BEGIN [A-Z ]*PRIVATE KEY-----' then 'chave privada'
    when t ~ '\m(sk|rk)[-_](live|test|proj|ant)[-_][A-Za-z0-9_-]{8,}' then 'chave de API'
    when t ~ '\msk-[A-Za-z0-9_-]{20,}' then 'chave de API'
    when t ~ '\m(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}' or t ~ '\mgithub_pat_[A-Za-z0-9_]{20,}' then 'token do GitHub'
    when t ~ '\mxox[abprs]-[A-Za-z0-9-]{10,}' then 'token do Slack'
    when t ~ '\mAKIA[0-9A-Z]{16}\M' then 'chave da AWS'
    when t ~ '\$aact_[A-Za-z0-9_]{10,}' then 'chave do Asaas'
    when t ~* '\m[a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@' then 'credencial em URL'
    when t ~* '\mbearer\s+[A-Za-z0-9._~+/=-]{20,}' then 'token Bearer'
    when t ~* '\m(password|passwd|senha|secret|api[_-]?key|token)\s*[:=]\s*["'']?(?=[A-Za-z0-9_+/=.-]*[0-9])[A-Za-z0-9_+/=.-]{12,}' then 'senha ou segredo atribuído'
    when t ~ '\m[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}\M' then 'CPF'
    when t ~ '\m[0-9]{2}\.[0-9]{3}\.[0-9]{3}/[0-9]{4}-[0-9]{2}\M' then 'CNPJ'
    when t ~* '[a-z0-9._%+-]+@[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}' then 'e-mail'
    when t ~ '(^|[^0-9A-Za-z])(\+?55[ .-]?)?\(?[1-9][0-9]\)?[ .-]?9[0-9]{4}[ .-]?[0-9]{4}([^0-9A-Za-z]|$)' then 'telefone'
    else null
  end;
$$;

-- O servidor (service role) também passa pelos gatilhos, que chamam estas funções.
grant usage on schema private to service_role;
revoke execute on function private.memoria_assinatura(text) from public, anon;
revoke execute on function private.memoria_versao_cmp(text, text) from public, anon;
revoke execute on function private.memoria_conteudo_proibido(text) from public, anon;
grant execute on function private.memoria_assinatura(text) to authenticated, service_role;
grant execute on function private.memoria_versao_cmp(text, text) to authenticated, service_role;
grant execute on function private.memoria_conteudo_proibido(text) to authenticated, service_role;

-- -----------------------------------------------------------------------------
-- Memória corretiva
-- -----------------------------------------------------------------------------
create table public.memoria_correcoes (
  id uuid primary key default gen_random_uuid(),
  escopo text not null check (escopo in ('organizacao', 'plataforma')),
  organization_id uuid references public.organizations (id) on delete cascade,
  sistema text not null check (char_length(sistema) between 1 and 60),
  componente text not null check (char_length(componente) between 1 and 80),
  tipo_problema text not null check (char_length(tipo_problema) between 1 and 60),
  titulo text not null check (char_length(titulo) between 3 and 200),
  problema text not null check (char_length(problema) between 3 and 4000),
  sintomas text check (sintomas is null or char_length(sintomas) <= 4000),
  contexto text check (contexto is null or char_length(contexto) <= 4000),
  assinatura_erro text check (assinatura_erro is null or char_length(assinatura_erro) <= 1000),
  assinatura_norm text generated always as (private.memoria_assinatura(assinatura_erro)) stored,
  causa_raiz text check (causa_raiz is null or char_length(causa_raiz) <= 4000),
  solucao text check (solucao is null or char_length(solucao) <= 4000),
  artefatos text[] not null default '{}' check (cardinality(artefatos) <= 100),
  versao_ref text check (versao_ref is null or char_length(versao_ref) <= 80),
  versao_min text check (versao_min is null or char_length(versao_min) <= 40),
  versao_max text check (versao_max is null or char_length(versao_max) <= 40),
  testes text check (testes is null or char_length(testes) <= 4000),
  resultado text check (resultado is null or char_length(resultado) <= 4000),
  limitacoes text check (limitacoes is null or char_length(limitacoes) <= 4000),
  quando_reutilizar text check (quando_reutilizar is null or char_length(quando_reutilizar) <= 2000),
  quando_nao_reutilizar text check (quando_nao_reutilizar is null or char_length(quando_nao_reutilizar) <= 2000),
  -- Aplicabilidade determinística: o contexto de quem busca precisa conter "condicoes" e não pode
  -- conter nenhum dos objetos de "exclusoes" (ex.: {"provedor": "zapi"}).
  condicoes jsonb not null default '{}'::jsonb check (jsonb_typeof(condicoes) = 'object' and pg_column_size(condicoes) <= 4000),
  exclusoes jsonb not null default '[]'::jsonb check (jsonb_typeof(exclusoes) = 'array' and pg_column_size(exclusoes) <= 4000),
  estado text not null default 'proposta'
    check (estado in ('proposta', 'em_investigacao', 'corrigida', 'validada', 'rejeitada', 'substituida')),
  substituida_por uuid references public.memoria_correcoes (id) on delete set null,
  origem text not null check (origem in ('humano', 'agente', 'sistema', 'importacao')),
  origem_ref text check (origem_ref is null or char_length(origem_ref) <= 300),
  criado_por uuid references auth.users (id) on delete set null,
  criado_em timestamptz not null default now(),
  atualizado_por uuid references auth.users (id) on delete set null,
  atualizado_em timestamptz not null default now(),
  validado_por uuid references auth.users (id) on delete set null,
  validado_em timestamptz,
  revisao integer not null default 1,
  -- versão do CONTEÚDO (independente de "revisao", que muda também com estado e metadados): só o
  -- gatilho altera; sobe a cada mudança substantiva. Evidências valem para uma versão.
  versao_conteudo integer not null default 1 check (versao_conteudo >= 1),
  conteudo_alterado_por uuid references auth.users (id) on delete set null,
  busca tsvector generated always as (to_tsvector('simple',
    coalesce(titulo, '') || ' ' || coalesce(problema, '') || ' ' || coalesce(sintomas, '') || ' ' ||
    coalesce(causa_raiz, '') || ' ' || coalesce(solucao, ''))) stored,
  constraint memoria_correcoes_escopo_ck check ((escopo = 'plataforma') = (organization_id is null)),
  constraint memoria_correcoes_versoes_ck check (versao_min is null or versao_max is null or private.memoria_versao_cmp(versao_min, versao_max) <= 0),
  constraint memoria_correcoes_substituida_ck check ((estado = 'substituida') = (substituida_por is not null) and substituida_por is distinct from id),
  constraint memoria_correcoes_validada_ck check ((estado = 'validada') <= (validado_em is not null)),
  unique (id, organization_id)
);
-- Duplicata: na mesma empresa (ou na plataforma), uma só correção ativa por sistema, componente e
-- assinatura do erro. Rejeitadas e substituídas não bloqueiam um registro novo.
create unique index memoria_correcoes_dup_uq on public.memoria_correcoes
  (coalesce(organization_id, '00000000-0000-0000-0000-000000000000'::uuid), sistema, componente, assinatura_norm)
  where assinatura_norm <> '' and estado not in ('rejeitada', 'substituida');
create index memoria_correcoes_busca_idx on public.memoria_correcoes
  (organization_id, sistema, componente, estado);
create index memoria_correcoes_assinatura_idx on public.memoria_correcoes (organization_id, assinatura_norm);
create index memoria_correcoes_texto_idx on public.memoria_correcoes using gin (busca);
create index memoria_correcoes_substituida_idx on public.memoria_correcoes (substituida_por) where substituida_por is not null;
create index memoria_correcoes_criado_por_idx on public.memoria_correcoes (criado_por);
create index memoria_correcoes_atualizado_por_idx on public.memoria_correcoes (atualizado_por);
create index memoria_correcoes_validado_por_idx on public.memoria_correcoes (validado_por);
create index memoria_correcoes_conteudo_alterado_por_idx on public.memoria_correcoes (conteudo_alterado_por);

-- Ocorrências (incidentes): cada vez que o problema aparece. Repetição da mesma assinatura com a
-- ocorrência ainda aberta só incrementa o contador (função memoria_registrar_ocorrencia).
create table public.memoria_ocorrencias (
  id uuid primary key default gen_random_uuid(),
  escopo text not null check (escopo in ('organizacao', 'plataforma')),
  organization_id uuid references public.organizations (id) on delete cascade,
  sistema text not null check (char_length(sistema) between 1 and 60),
  componente text not null check (char_length(componente) between 1 and 80),
  tipo_problema text not null check (char_length(tipo_problema) between 1 and 60),
  titulo text not null check (char_length(titulo) between 3 and 200),
  descricao text check (descricao is null or char_length(descricao) <= 4000),
  contexto text check (contexto is null or char_length(contexto) <= 4000),
  assinatura_erro text not null check (char_length(assinatura_erro) between 1 and 1000),
  assinatura_norm text generated always as (private.memoria_assinatura(assinatura_erro)) stored,
  versao text check (versao is null or char_length(versao) <= 80),
  estado text not null default 'aberta' check (estado in ('aberta', 'resolvida', 'descartada')),
  contagem integer not null default 1 check (contagem >= 1),
  primeira_em timestamptz not null default now(),
  ultima_em timestamptz not null default now(),
  correcao_id uuid,
  origem text not null check (origem in ('humano', 'agente', 'sistema', 'importacao')),
  origem_ref text check (origem_ref is null or char_length(origem_ref) <= 300),
  criado_por uuid references auth.users (id) on delete set null,
  atualizado_em timestamptz not null default now(),
  revisao integer not null default 1,
  constraint memoria_ocorrencias_escopo_ck check ((escopo = 'plataforma') = (organization_id is null)),
  -- a correção vinculada é da mesma empresa (chave composta)
  constraint memoria_ocorrencias_correcao_fk foreign key (correcao_id, organization_id)
    references public.memoria_correcoes (id, organization_id) on delete set null (correcao_id)
);
create unique index memoria_ocorrencias_aberta_uq on public.memoria_ocorrencias
  (coalesce(organization_id, '00000000-0000-0000-0000-000000000000'::uuid), sistema, componente, assinatura_norm)
  where estado = 'aberta';
create index memoria_ocorrencias_org_idx on public.memoria_ocorrencias (organization_id, ultima_em desc);
create index memoria_ocorrencias_correcao_idx on public.memoria_ocorrencias (correcao_id) where correcao_id is not null;
create index memoria_ocorrencias_criado_por_idx on public.memoria_ocorrencias (criado_por);

-- Evidências: somente acréscimo. Sugestão de IA fica registrada, mas nunca valida nada.
create table public.memoria_evidencias (
  id uuid primary key default gen_random_uuid(),
  correcao_id uuid not null,
  organization_id uuid,
  tipo text not null check (tipo in ('teste_automatizado', 'ci', 'monitoramento_producao', 'revisao_humana',
                                     'auditoria_independente', 'registro_manual', 'sugestao_ia')),
  resultado text not null check (resultado in ('aprovado', 'reprovado', 'inconclusivo')),
  resumo text not null check (char_length(resumo) between 3 and 4000),
  referencia text check (referencia is null or char_length(referencia) <= 500),
  versao text check (versao is null or char_length(versao) <= 80),
  registrado_por uuid references auth.users (id) on delete set null,
  registrado_em timestamptz not null default now(),
  -- definidos pelo gatilho (o valor do cliente é ignorado): versão do conteúdo da correção no momento
  -- do registro e por onde a evidência entrou (usuário autenticado ou servidor)
  versao_conteudo integer not null default 1 check (versao_conteudo >= 1),
  origem_registro text not null default 'usuario' check (origem_registro in ('usuario', 'servidor')),
  constraint memoria_evidencias_correcao_fk foreign key (correcao_id, organization_id)
    references public.memoria_correcoes (id, organization_id) on delete cascade
);
create index memoria_evidencias_correcao_idx on public.memoria_evidencias (correcao_id, versao_conteudo, registrado_em);
create index memoria_evidencias_org_idx on public.memoria_evidencias (organization_id);
create index memoria_evidencias_registrado_por_idx on public.memoria_evidencias (registrado_por);

-- -----------------------------------------------------------------------------
-- Memória de evolução (separada: decisões de produto não se misturam com correções)
-- -----------------------------------------------------------------------------
create table public.memoria_evolucao (
  id uuid primary key default gen_random_uuid(),
  escopo text not null check (escopo in ('organizacao', 'plataforma')),
  organization_id uuid references public.organizations (id) on delete cascade,
  tipo text not null check (tipo in ('ideia', 'funcionalidade', 'decisao_arquitetural', 'requisito', 'melhoria',
                                     'limitacao', 'objetivo_comercial', 'roadmap', 'decisao_produto', 'integracao')),
  sistema text check (sistema is null or char_length(sistema) between 1 and 60),
  componente text check (componente is null or char_length(componente) between 1 and 80),
  titulo text not null check (char_length(titulo) between 3 and 200),
  descricao text not null check (char_length(descricao) between 3 and 6000),
  justificativa text check (justificativa is null or char_length(justificativa) <= 4000),
  estado text not null default 'aberta'
    check (estado in ('aberta', 'em_analise', 'aprovada', 'rejeitada', 'implementada', 'substituida')),
  decisao text check (decisao is null or char_length(decisao) <= 4000),
  decidido_por uuid references auth.users (id) on delete set null,
  decidido_em timestamptz,
  prioridade smallint check (prioridade is null or prioridade between 1 and 5),
  horizonte text check (horizonte is null or char_length(horizonte) <= 40),
  etiquetas text[] not null default '{}' check (cardinality(etiquetas) <= 20),
  substituida_por uuid references public.memoria_evolucao (id) on delete set null,
  origem text not null check (origem in ('humano', 'agente', 'sistema', 'importacao')),
  origem_ref text check (origem_ref is null or char_length(origem_ref) <= 300),
  criado_por uuid references auth.users (id) on delete set null,
  criado_em timestamptz not null default now(),
  atualizado_por uuid references auth.users (id) on delete set null,
  atualizado_em timestamptz not null default now(),
  revisao integer not null default 1,
  constraint memoria_evolucao_escopo_ck check ((escopo = 'plataforma') = (organization_id is null)),
  constraint memoria_evolucao_decisao_ck check ((estado in ('aprovada', 'rejeitada')) <= (decidido_em is not null and decisao is not null)),
  constraint memoria_evolucao_substituida_ck check ((estado = 'substituida') = (substituida_por is not null) and substituida_por is distinct from id),
  unique (id, organization_id)
);
create index memoria_evolucao_org_idx on public.memoria_evolucao (organization_id, tipo, estado);
create index memoria_evolucao_substituida_idx on public.memoria_evolucao (substituida_por) where substituida_por is not null;
create index memoria_evolucao_criado_por_idx on public.memoria_evolucao (criado_por);
create index memoria_evolucao_atualizado_por_idx on public.memoria_evolucao (atualizado_por);
create index memoria_evolucao_decidido_por_idx on public.memoria_evolucao (decidido_por);

-- Vínculos entre registros (causa, incidente, solução, decisão). Sempre na mesma empresa.
create table public.memoria_vinculos (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid references public.organizations (id) on delete cascade,
  de_tipo text not null check (de_tipo in ('correcao', 'ocorrencia', 'evolucao')),
  de_id uuid not null,
  para_tipo text not null check (para_tipo in ('correcao', 'ocorrencia', 'evolucao')),
  para_id uuid not null,
  relacao text not null check (relacao in ('causa_de', 'resolve', 'relacionada', 'substitui', 'originou', 'depende_de')),
  criado_por uuid references auth.users (id) on delete set null,
  criado_em timestamptz not null default now(),
  constraint memoria_vinculos_distintos_ck check (de_id <> para_id),
  unique (de_tipo, de_id, para_tipo, para_id, relacao)
);
create index memoria_vinculos_org_idx on public.memoria_vinculos (organization_id);
create index memoria_vinculos_para_idx on public.memoria_vinculos (para_tipo, para_id);
create index memoria_vinculos_criado_por_idx on public.memoria_vinculos (criado_por);

-- Histórico: toda criação, alteração e mudança de estado, gravado só pelos gatilhos.
create table public.memoria_historico (
  id bigint generated always as identity primary key,
  organization_id uuid references public.organizations (id) on delete cascade,
  tabela text not null check (tabela in ('memoria_correcoes', 'memoria_ocorrencias', 'memoria_evolucao', 'memoria_evidencias', 'memoria_vinculos')),
  registro_id uuid not null,
  acao text not null check (acao in ('criacao', 'alteracao', 'estado', 'exclusao')),
  ator uuid,
  papel text not null,
  estado_anterior text,
  estado_novo text,
  campos text[] not null default '{}',
  anterior jsonb,
  revisao integer,
  em timestamptz not null default clock_timestamp()
);
create index memoria_historico_registro_idx on public.memoria_historico (registro_id, id);
create index memoria_historico_org_idx on public.memoria_historico (organization_id, id desc);

-- -----------------------------------------------------------------------------
-- Gatilhos: conteúdo, estados, imutabilidade e histórico
-- -----------------------------------------------------------------------------

-- Recusa segredo ou dado pessoal em qualquer campo de texto do registro.
create or replace function private.memoria_conferir_conteudo()
returns trigger language plpgsql set search_path = '' as $$
declare
  k text;
  v jsonb;
  motivo text;
begin
  for k, v in select * from jsonb_each(to_jsonb(new)) loop
    -- identificadores e datas não são texto livre (e um uuid pode ter 11 dígitos seguidos)
    if k in ('id', 'busca', 'assinatura_norm') or k like '%\_id' or k like '%\_por' or k like '%\_em' then continue; end if;
    if jsonb_typeof(v) in ('string', 'array', 'object') then
      motivo := private.memoria_conteudo_proibido(case when jsonb_typeof(v) = 'string' then v #>> '{}' else v::text end);
      if motivo is not null then
        raise exception 'memória: o campo % contém conteúdo proibido (%): remova antes de gravar', k, motivo
          using errcode = '22023';
      end if;
    end if;
  end loop;
  return new;
end $$;

-- Evidência com teste aprovado E revisão humana/auditoria aprovada DA VERSÃO ATUAL do conteúdo, sem
-- reprovação dessa versão depois (da validação, se p_desde vier, ou da última aprovação dessa versão).
-- Evidências de versões anteriores ficam no histórico, mas não comprovam nem contestam o conteúdo atual.
create or replace function private.memoria_tem_validacao(p_correcao uuid, p_desde timestamptz default null)
returns boolean language sql stable security definer set search_path = '' as $$
  with atual as (select c.versao_conteudo v from public.memoria_correcoes c where c.id = p_correcao),
  ev as (select e.* from public.memoria_evidencias e, atual where e.correcao_id = p_correcao and e.versao_conteudo = atual.v)
  select exists (select 1 from ev where ev.resultado = 'aprovado' and ev.tipo in ('teste_automatizado', 'ci', 'monitoramento_producao'))
     and exists (select 1 from ev where ev.resultado = 'aprovado' and ev.tipo in ('revisao_humana', 'auditoria_independente'))
     and not exists (select 1 from ev where ev.resultado = 'reprovado'
                   and ev.tipo in ('teste_automatizado', 'ci', 'monitoramento_producao', 'revisao_humana', 'auditoria_independente')
                   and ev.registrado_em >= coalesce(p_desde, (select max(a.registrado_em) from ev a where a.resultado = 'aprovado')));
$$;
revoke execute on function private.memoria_tem_validacao(uuid, timestamptz) from public, anon;
grant execute on function private.memoria_tem_validacao(uuid, timestamptz) to authenticated, service_role;

-- Dono da plataforma: o mecanismo que já existe (private.house_accounts, o mesmo de public.is_house()).
-- plpgsql: o corpo só é resolvido na execução (house_accounts é @supabase-only).
create or replace function private.memoria_dono_plataforma()
returns boolean language plpgsql stable security definer set search_path = '' as $$
begin
  if (select auth.uid()) is null then
    return false;
  end if;
  return exists (
    select 1 from private.house_accounts h
    join auth.users u on lower(u.email) = h.email
    where u.id = (select auth.uid()));
end $$;

-- Quem decide pela memória (validar, aprovar/rejeitar, revisar): usuário AUTENTICADO com papel. Sem
-- auth.uid() (servidor, service role, sessão sem usuário) a resposta é sempre não.
create or replace function private.memoria_pode_decidir(p_org uuid)
returns boolean language plpgsql stable security definer set search_path = '' as $$
begin
  if (select auth.uid()) is null then
    return false;
  end if;
  if p_org is null then
    return private.memoria_dono_plataforma();
  end if;
  return private.has_role(p_org, array['owner', 'admin']::public.member_role[]);
end $$;

-- Quem lê e grava pelo RLS: membro com acesso à empresa; na plataforma, só a conta da casa.
create or replace function private.memoria_pode_acessar(p_org uuid)
returns boolean language plpgsql stable security definer set search_path = '' as $$
begin
  if p_org is null then
    return private.memoria_dono_plataforma();
  end if;
  return private.can_access(p_org);
end $$;
revoke execute on function private.memoria_dono_plataforma() from public, anon;
revoke execute on function private.memoria_pode_decidir(uuid) from public, anon;
revoke execute on function private.memoria_pode_acessar(uuid) from public, anon;
grant execute on function private.memoria_dono_plataforma() to authenticated, service_role;
grant execute on function private.memoria_pode_decidir(uuid) to authenticated, service_role;
grant execute on function private.memoria_pode_acessar(uuid) to authenticated, service_role;

create or replace function private.memoria_correcoes_antes()
returns trigger language plpgsql set search_path = '' as $$
declare
  permitido boolean;
  substantivo boolean;
  sub record;
begin
  if tg_op = 'INSERT' then
    if new.estado not in ('proposta', 'em_investigacao', 'corrigida') then
      raise exception 'memória: uma correção nasce como proposta, em investigação ou corrigida (não %)', new.estado using errcode = '22023';
    end if;
    new.criado_por := (select auth.uid());
    new.atualizado_por := new.criado_por;
    new.criado_em := now();
    new.atualizado_em := now();
    new.validado_por := null;
    new.validado_em := null;
    new.revisao := 1;
    new.versao_conteudo := 1;
    new.conteudo_alterado_por := new.criado_por;
    return new;
  end if;

  -- UPDATE
  if new.id <> old.id or new.escopo <> old.escopo or new.organization_id is distinct from old.organization_id
     or new.origem <> old.origem or new.origem_ref is distinct from old.origem_ref
     or new.criado_por is distinct from old.criado_por or new.criado_em <> old.criado_em then
    raise exception 'memória: identidade, empresa e origem de uma correção não mudam' using errcode = '22023';
  end if;

  substantivo := row(new.sistema, new.componente, new.tipo_problema, new.titulo, new.problema, new.sintomas, new.contexto,
                     new.assinatura_erro, new.causa_raiz, new.solucao, new.artefatos, new.versao_ref, new.versao_min, new.versao_max,
                     new.testes, new.resultado, new.limitacoes, new.quando_reutilizar, new.quando_nao_reutilizar,
                     new.condicoes, new.exclusoes)
             is distinct from
                 row(old.sistema, old.componente, old.tipo_problema, old.titulo, old.problema, old.sintomas, old.contexto,
                     old.assinatura_erro, old.causa_raiz, old.solucao, old.artefatos, old.versao_ref, old.versao_min, old.versao_max,
                     old.testes, old.resultado, old.limitacoes, old.quando_reutilizar, old.quando_nao_reutilizar,
                     old.condicoes, old.exclusoes);
  if substantivo and old.estado in ('validada', 'rejeitada', 'substituida') then
    raise exception 'memória: correção % não pode ter o conteúdo alterado; registre uma nova que a substitua', old.estado
      using errcode = '22023';
  end if;
  if substantivo and new.estado = 'validada' then
    raise exception 'memória: alterar o conteúdo e validar são operações separadas (a evidência precisa ser da versão nova)'
      using errcode = '22023';
  end if;
  -- versão do conteúdo: só o gatilho define; sobe somente com mudança substantiva
  if substantivo then
    new.versao_conteudo := old.versao_conteudo + 1;
    new.conteudo_alterado_por := (select auth.uid());
  else
    new.versao_conteudo := old.versao_conteudo;
    new.conteudo_alterado_por := old.conteudo_alterado_por;
  end if;

  if new.estado <> old.estado then
    permitido := case old.estado
      when 'proposta' then new.estado in ('em_investigacao', 'corrigida', 'rejeitada')
      when 'em_investigacao' then new.estado in ('proposta', 'corrigida', 'rejeitada')
      when 'corrigida' then new.estado in ('em_investigacao', 'validada', 'rejeitada')
      when 'validada' then new.estado in ('em_investigacao', 'substituida')
      else false
    end;
    if not permitido then
      raise exception 'memória: transição de estado não permitida (% → %)', old.estado, new.estado using errcode = '22023';
    end if;
    if new.estado = 'validada' then
      -- autorização antes de tudo: sem usuário autenticado com papel, ninguém valida (nem o servidor)
      if not private.memoria_pode_decidir(new.organization_id) then
        raise exception 'memória: validar exige usuário autenticado que seja dono ou administrador da empresa (na plataforma, a conta da casa)'
          using errcode = '42501';
      end if;
      if not private.memoria_tem_validacao(new.id) then
        raise exception 'memória: validar exige evidência aprovada de teste e de revisão humana ou auditoria independente da versão atual do conteúdo, sem reprovação posterior'
          using errcode = '22023';
      end if;
      new.validado_por := (select auth.uid());
      new.validado_em := now();
    elsif old.estado = 'validada' and new.estado = 'em_investigacao' then
      new.validado_por := null;
      new.validado_em := null;
    end if;
    if new.estado = 'substituida' then
      select c.organization_id, c.estado into sub from public.memoria_correcoes c where c.id = new.substituida_por;
      if not found or sub.organization_id is distinct from new.organization_id then
        raise exception 'memória: a correção substituta precisa existir na mesma empresa' using errcode = '22023';
      end if;
    end if;
  else
    -- sem mudança de estado, a validação não pode ser forjada
    new.validado_por := old.validado_por;
    new.validado_em := old.validado_em;
    if new.substituida_por is distinct from old.substituida_por then
      raise exception 'memória: substituida_por só muda junto com o estado' using errcode = '22023';
    end if;
  end if;

  new.atualizado_por := (select auth.uid());
  new.atualizado_em := now();
  new.revisao := old.revisao + 1;
  return new;
end $$;

create or replace function private.memoria_ocorrencias_antes()
returns trigger language plpgsql set search_path = '' as $$
begin
  if new.correcao_id is not null and (tg_op = 'INSERT' or new.correcao_id is distinct from old.correcao_id)
     and not exists (select 1 from public.memoria_correcoes c
                     where c.id = new.correcao_id and c.organization_id is not distinct from new.organization_id) then
    raise exception 'memória: a correção vinculada precisa existir na mesma empresa' using errcode = '42501';
  end if;
  if tg_op = 'INSERT' then
    new.criado_por := (select auth.uid());
    new.revisao := 1;
    new.contagem := 1;
    new.primeira_em := now();
    new.ultima_em := now();
    new.atualizado_em := now();
    return new;
  end if;
  if new.id <> old.id or new.escopo <> old.escopo or new.organization_id is distinct from old.organization_id
     or new.assinatura_erro <> old.assinatura_erro or new.sistema <> old.sistema or new.componente <> old.componente
     or new.primeira_em <> old.primeira_em or new.criado_por is distinct from old.criado_por or new.origem <> old.origem then
    raise exception 'memória: identidade, empresa e assinatura de uma ocorrência não mudam' using errcode = '22023';
  end if;
  if new.contagem < old.contagem then
    raise exception 'memória: a contagem de uma ocorrência não diminui' using errcode = '22023';
  end if;
  new.atualizado_em := now();
  new.revisao := old.revisao + 1;
  return new;
end $$;

create or replace function private.memoria_evolucao_antes()
returns trigger language plpgsql set search_path = '' as $$
declare
  sub record;
begin
  if tg_op = 'INSERT' then
    if new.estado not in ('aberta', 'em_analise') then
      raise exception 'memória: um item de evolução nasce aberto ou em análise (não %)', new.estado using errcode = '22023';
    end if;
    new.criado_por := (select auth.uid());
    new.atualizado_por := new.criado_por;
    new.criado_em := now();
    new.atualizado_em := now();
    new.decidido_por := null;
    new.decidido_em := null;
    new.revisao := 1;
    return new;
  end if;
  if new.id <> old.id or new.escopo <> old.escopo or new.organization_id is distinct from old.organization_id
     or new.origem <> old.origem or new.criado_por is distinct from old.criado_por or new.criado_em <> old.criado_em then
    raise exception 'memória: identidade, empresa e origem de um item de evolução não mudam' using errcode = '22023';
  end if;
  if new.estado <> old.estado then
    if old.estado in ('rejeitada', 'substituida') or (old.estado = 'implementada' and new.estado <> 'substituida') then
      raise exception 'memória: transição de estado não permitida (% → %)', old.estado, new.estado using errcode = '22023';
    end if;
    if new.estado in ('aprovada', 'rejeitada') then
      if not private.memoria_pode_decidir(new.organization_id) then
        raise exception 'memória: aprovar ou rejeitar exige usuário autenticado que seja dono ou administrador da empresa (na plataforma, a conta da casa)'
          using errcode = '42501';
      end if;
      new.decidido_por := (select auth.uid());
      new.decidido_em := now();
    end if;
    if new.estado = 'substituida' then
      select e.organization_id into sub from public.memoria_evolucao e where e.id = new.substituida_por;
      if not found or sub.organization_id is distinct from new.organization_id then
        raise exception 'memória: o item substituto precisa existir na mesma empresa' using errcode = '22023';
      end if;
    end if;
  else
    new.decidido_por := old.decidido_por;
    new.decidido_em := old.decidido_em;
    if new.decisao is distinct from old.decisao and old.estado in ('aprovada', 'rejeitada') then
      raise exception 'memória: a decisão registrada não muda; registre um novo item que a substitua' using errcode = '22023';
    end if;
  end if;
  new.atualizado_por := (select auth.uid());
  new.atualizado_em := now();
  new.revisao := old.revisao + 1;
  return new;
end $$;

-- Evidência: empresa vem da correção; quem registrou é quem está autenticado. Nunca muda.
create or replace function private.memoria_evidencias_antes()
returns trigger language plpgsql set search_path = '' as $$
declare
  cor record;
  ator uuid := (select auth.uid());
begin
  if tg_op = 'INSERT' then
    -- trava a correção até o fim da transação: a versão do conteúdo não muda entre ler e gravar
    select c.organization_id, c.estado, c.versao_conteudo, c.conteudo_alterado_por into cor
      from public.memoria_correcoes c where c.id = new.correcao_id for share;
    if not found then
      raise exception 'memória: correção inexistente' using errcode = '23503';
    end if;
    if new.organization_id is distinct from cor.organization_id then
      raise exception 'memória: a evidência precisa ser da mesma empresa da correção' using errcode = '42501';
    end if;
    if cor.estado in ('rejeitada', 'substituida') then
      raise exception 'memória: correção % não recebe evidência nova', cor.estado using errcode = '22023';
    end if;
    if new.tipo in ('teste_automatizado', 'ci', 'monitoramento_producao') then
      -- resultado de máquina: só pelo servidor (service role, sem usuário) e com referência rastreável
      if current_user <> 'service_role' or ator is not null then
        raise exception 'memória: evidência % só é registrada pelo servidor, não por um usuário', new.tipo using errcode = '42501';
      end if;
      if new.referencia is null or btrim(new.referencia) = '' then
        raise exception 'memória: evidência % exige referência (execução, commit ou painel)', new.tipo using errcode = '22023';
      end if;
    elsif new.tipo in ('revisao_humana', 'auditoria_independente') then
      -- julgamento humano: usuário autenticado com papel, e não o autor da última alteração do conteúdo
      if not private.memoria_pode_decidir(new.organization_id) then
        raise exception 'memória: % exige usuário autenticado que seja dono ou administrador da empresa (na plataforma, a conta da casa)', new.tipo
          using errcode = '42501';
      end if;
      if cor.conteudo_alterado_por is not null and cor.conteudo_alterado_por = ator then
        raise exception 'memória: % não é independente: quem fez a última alteração do conteúdo não revisa a própria correção', new.tipo
          using errcode = '42501';
      end if;
    end if;
    new.versao_conteudo := cor.versao_conteudo;
    new.origem_registro := case when ator is null then 'servidor' else 'usuario' end;
    new.registrado_por := ator;
    new.registrado_em := clock_timestamp();
    return new;
  end if;
  -- UPDATE/DELETE: só a exclusão em cascata da própria empresa (ou da correção apagada junto)
  if tg_op = 'DELETE' and (old.organization_id is not null and not exists (select 1 from public.organizations o where o.id = old.organization_id)) then
    return old;
  end if;
  raise exception 'memória: evidência não se altera nem se apaga' using errcode = '42501';
end $$;

-- Correções, evolução e ocorrências: não se apagam (o histórico é a trilha). Só a exclusão da
-- empresa inteira leva junto a memória dela.
create or replace function private.memoria_sem_exclusao()
returns trigger language plpgsql set search_path = '' as $$
begin
  if old.organization_id is not null and not exists (select 1 from public.organizations o where o.id = old.organization_id) then
    return old;
  end if;
  raise exception 'memória: registros não se apagam; use os estados (rejeitada, substituida, descartada)' using errcode = '42501';
end $$;

create or replace function private.memoria_vinculos_antes()
returns trigger language plpgsql set search_path = '' as $$
declare
  org_de uuid;
  org_para uuid;
  n_de integer;
  n_para integer;
begin
  if tg_op = 'DELETE' then
    if old.organization_id is not null and not exists (select 1 from public.organizations o where o.id = old.organization_id) then
      return old;
    end if;
    raise exception 'memória: vínculos não se apagam' using errcode = '42501';
  end if;
  if tg_op = 'UPDATE' then
    raise exception 'memória: vínculos não se alteram' using errcode = '42501';
  end if;
  execute format('select organization_id from public.%I where id = $1',
                 case new.de_tipo when 'correcao' then 'memoria_correcoes' when 'ocorrencia' then 'memoria_ocorrencias' else 'memoria_evolucao' end)
    into org_de using new.de_id;
  -- EXECUTE não atualiza FOUND: a contagem vem do GET DIAGNOSTICS
  get diagnostics n_de = row_count;
  execute format('select organization_id from public.%I where id = $1',
                 case new.para_tipo when 'correcao' then 'memoria_correcoes' when 'ocorrencia' then 'memoria_ocorrencias' else 'memoria_evolucao' end)
    into org_para using new.para_id;
  -- EXECUTE não atualiza FOUND: a contagem vem do GET DIAGNOSTICS
  get diagnostics n_para = row_count;
  if n_de = 0 or n_para = 0 then
    raise exception 'memória: vínculo com registro inexistente' using errcode = '23503';
  end if;
  if org_de is distinct from org_para or org_de is distinct from new.organization_id then
    raise exception 'memória: vínculo só entre registros da mesma empresa' using errcode = '42501';
  end if;
  new.criado_por := (select auth.uid());
  new.criado_em := now();
  return new;
end $$;

-- Histórico (security definer: o usuário não grava nem altera o histórico diretamente).
create or replace function private.memoria_registrar_historico()
returns trigger language plpgsql security definer set search_path = '' as $$
declare
  antes jsonb;
  depois jsonb;
  campos text[];
  ant jsonb;
  reg jsonb;
  -- papel de quem fez a operação (authenticated, service_role...). Dentro de uma função SECURITY DEFINER,
  -- current_user é o dono da função; o papel da sessão continua no parâmetro "role" (SET ROLE do Supabase).
  papel_sessao text := coalesce(nullif(current_setting('role', true), 'none'), session_user);
begin
  if tg_op = 'DELETE' then
    reg := to_jsonb(old);
    -- exclusão em cascata da empresa: o histórico dela também vai embora
    if (reg ->> 'organization_id') is not null
       and not exists (select 1 from public.organizations o where o.id = (reg ->> 'organization_id')::uuid) then
      return old;
    end if;
    insert into public.memoria_historico (organization_id, tabela, registro_id, acao, ator, papel, estado_anterior, anterior)
    values ((reg ->> 'organization_id')::uuid, tg_table_name, (reg ->> 'id')::uuid, 'exclusao', (select auth.uid()), papel_sessao,
            reg ->> 'estado', reg - 'busca');
    return old;
  end if;
  depois := to_jsonb(new) - 'busca' - 'assinatura_norm';
  if tg_op = 'INSERT' then
    insert into public.memoria_historico (organization_id, tabela, registro_id, acao, ator, papel, estado_novo, revisao)
    values ((depois ->> 'organization_id')::uuid, tg_table_name, (depois ->> 'id')::uuid, 'criacao', (select auth.uid()), papel_sessao,
            depois ->> 'estado', (depois ->> 'revisao')::integer);
    return new;
  end if;
  antes := to_jsonb(old) - 'busca' - 'assinatura_norm';
  select coalesce(array_agg(k order by k), '{}'), coalesce(jsonb_object_agg(k, antes -> k), '{}'::jsonb)
    into campos, ant
  from jsonb_object_keys(depois) k
  where k not in ('atualizado_em', 'atualizado_por', 'revisao', 'ultima_em')
    and (antes -> k) is distinct from (depois -> k);
  if cardinality(campos) = 0 and (antes ->> 'contagem') is not distinct from (depois ->> 'contagem') then
    return new;
  end if;
  insert into public.memoria_historico (organization_id, tabela, registro_id, acao, ator, papel, estado_anterior, estado_novo, campos, anterior, revisao)
  values ((depois ->> 'organization_id')::uuid, tg_table_name, (depois ->> 'id')::uuid,
          case when (antes ->> 'estado') is distinct from (depois ->> 'estado') then 'estado' else 'alteracao' end,
          (select auth.uid()), papel_sessao, antes ->> 'estado', depois ->> 'estado', campos, ant, (depois ->> 'revisao')::integer);
  return new;
end $$;

revoke execute on function private.memoria_conferir_conteudo() from public, anon, authenticated;
revoke execute on function private.memoria_correcoes_antes() from public, anon, authenticated;
revoke execute on function private.memoria_ocorrencias_antes() from public, anon, authenticated;
revoke execute on function private.memoria_evolucao_antes() from public, anon, authenticated;
revoke execute on function private.memoria_evidencias_antes() from public, anon, authenticated;
revoke execute on function private.memoria_sem_exclusao() from public, anon, authenticated;
revoke execute on function private.memoria_vinculos_antes() from public, anon, authenticated;
revoke execute on function private.memoria_registrar_historico() from public, anon, authenticated;

create trigger memoria_correcoes_conteudo before insert or update on public.memoria_correcoes
  for each row execute function private.memoria_conferir_conteudo();
create trigger memoria_correcoes_regras before insert or update on public.memoria_correcoes
  for each row execute function private.memoria_correcoes_antes();
create trigger memoria_correcoes_sem_exclusao before delete on public.memoria_correcoes
  for each row execute function private.memoria_sem_exclusao();
create trigger memoria_correcoes_historico after insert or update or delete on public.memoria_correcoes
  for each row execute function private.memoria_registrar_historico();

create trigger memoria_ocorrencias_conteudo before insert or update on public.memoria_ocorrencias
  for each row execute function private.memoria_conferir_conteudo();
create trigger memoria_ocorrencias_regras before insert or update on public.memoria_ocorrencias
  for each row execute function private.memoria_ocorrencias_antes();
create trigger memoria_ocorrencias_sem_exclusao before delete on public.memoria_ocorrencias
  for each row execute function private.memoria_sem_exclusao();
create trigger memoria_ocorrencias_historico after insert or update or delete on public.memoria_ocorrencias
  for each row execute function private.memoria_registrar_historico();

create trigger memoria_evolucao_conteudo before insert or update on public.memoria_evolucao
  for each row execute function private.memoria_conferir_conteudo();
create trigger memoria_evolucao_regras before insert or update on public.memoria_evolucao
  for each row execute function private.memoria_evolucao_antes();
create trigger memoria_evolucao_sem_exclusao before delete on public.memoria_evolucao
  for each row execute function private.memoria_sem_exclusao();
create trigger memoria_evolucao_historico after insert or update or delete on public.memoria_evolucao
  for each row execute function private.memoria_registrar_historico();

create trigger memoria_evidencias_conteudo before insert on public.memoria_evidencias
  for each row execute function private.memoria_conferir_conteudo();
create trigger memoria_evidencias_regras before insert or update or delete on public.memoria_evidencias
  for each row execute function private.memoria_evidencias_antes();
create trigger memoria_evidencias_historico after insert on public.memoria_evidencias
  for each row execute function private.memoria_registrar_historico();

create trigger memoria_vinculos_regras before insert or update or delete on public.memoria_vinculos
  for each row execute function private.memoria_vinculos_antes();
create trigger memoria_vinculos_historico after insert on public.memoria_vinculos
  for each row execute function private.memoria_registrar_historico();

-- Histórico: imutável para todos (inclusive o servidor), menos a cascata da empresa.
create or replace function private.memoria_historico_imutavel()
returns trigger language plpgsql set search_path = '' as $$
begin
  if tg_op = 'DELETE' and old.organization_id is not null
     and not exists (select 1 from public.organizations o where o.id = old.organization_id) then
    return old;
  end if;
  raise exception 'memória: o histórico não se altera nem se apaga' using errcode = '42501';
end $$;
revoke execute on function private.memoria_historico_imutavel() from public, anon, authenticated;
create trigger memoria_historico_imutavel before update or delete on public.memoria_historico
  for each row execute function private.memoria_historico_imutavel();

-- -----------------------------------------------------------------------------
-- RLS: registros de empresa para quem tem acesso a ela; registros de plataforma só para a conta da casa
-- (o dono da plataforma, mesmo mecanismo de public.is_house()). O servidor (service role) ignora o RLS,
-- mas os gatilhos continuam valendo para ele.
-- -----------------------------------------------------------------------------
alter table public.memoria_correcoes enable row level security;
alter table public.memoria_ocorrencias enable row level security;
alter table public.memoria_evidencias enable row level security;
alter table public.memoria_evolucao enable row level security;
alter table public.memoria_vinculos enable row level security;
alter table public.memoria_historico enable row level security;

create policy memoria_correcoes_select on public.memoria_correcoes for select to authenticated
  using (private.memoria_pode_acessar(organization_id));
create policy memoria_correcoes_insert on public.memoria_correcoes for insert to authenticated
  with check ((escopo = 'plataforma') = (organization_id is null) and private.memoria_pode_acessar(organization_id));
create policy memoria_correcoes_update on public.memoria_correcoes for update to authenticated
  using (private.memoria_pode_acessar(organization_id))
  with check (private.memoria_pode_acessar(organization_id));

create policy memoria_ocorrencias_select on public.memoria_ocorrencias for select to authenticated
  using (private.memoria_pode_acessar(organization_id));
create policy memoria_ocorrencias_insert on public.memoria_ocorrencias for insert to authenticated
  with check ((escopo = 'plataforma') = (organization_id is null) and private.memoria_pode_acessar(organization_id));
create policy memoria_ocorrencias_update on public.memoria_ocorrencias for update to authenticated
  using (private.memoria_pode_acessar(organization_id))
  with check (private.memoria_pode_acessar(organization_id));

create policy memoria_evidencias_select on public.memoria_evidencias for select to authenticated
  using (private.memoria_pode_acessar(organization_id));
create policy memoria_evidencias_insert on public.memoria_evidencias for insert to authenticated
  with check (private.memoria_pode_acessar(organization_id));

create policy memoria_evolucao_select on public.memoria_evolucao for select to authenticated
  using (private.memoria_pode_acessar(organization_id));
create policy memoria_evolucao_insert on public.memoria_evolucao for insert to authenticated
  with check ((escopo = 'plataforma') = (organization_id is null) and private.memoria_pode_acessar(organization_id));
create policy memoria_evolucao_update on public.memoria_evolucao for update to authenticated
  using (private.memoria_pode_acessar(organization_id))
  with check (private.memoria_pode_acessar(organization_id));

create policy memoria_vinculos_select on public.memoria_vinculos for select to authenticated
  using (private.memoria_pode_acessar(organization_id));
create policy memoria_vinculos_insert on public.memoria_vinculos for insert to authenticated
  with check (private.memoria_pode_acessar(organization_id));

create policy memoria_historico_select on public.memoria_historico for select to authenticated
  using (private.memoria_pode_acessar(organization_id));

-- Permissões mínimas: anônimo não alcança nada; usuário não apaga nem grava o histórico.
revoke all on public.memoria_correcoes, public.memoria_ocorrencias, public.memoria_evidencias,
              public.memoria_evolucao, public.memoria_vinculos, public.memoria_historico from anon;
revoke delete, truncate on public.memoria_correcoes, public.memoria_ocorrencias, public.memoria_evidencias,
              public.memoria_evolucao, public.memoria_vinculos from authenticated;
revoke update on public.memoria_evidencias, public.memoria_vinculos from authenticated;
revoke insert, update, delete, truncate on public.memoria_historico from authenticated;

-- -----------------------------------------------------------------------------
-- Registro de ocorrência com deduplicação (mesma assinatura aberta → incrementa)
-- -----------------------------------------------------------------------------
create or replace function public.memoria_registrar_ocorrencia(
  p_escopo text, p_org uuid, p_sistema text, p_componente text, p_tipo_problema text,
  p_titulo text, p_assinatura text, p_descricao text default null, p_contexto text default null,
  p_versao text default null, p_origem text default 'sistema', p_origem_ref text default null)
returns table (id uuid, contagem integer, nova boolean)
language plpgsql security invoker set search_path = '' as $$
declare
  achado record;
begin
  if p_escopo = 'plataforma' and p_org is not null or p_escopo = 'organizacao' and p_org is null then
    raise exception 'memória: escopo e empresa não combinam' using errcode = '22023';
  end if;
  select o.id, o.contagem into achado from public.memoria_ocorrencias o
   where o.organization_id is not distinct from p_org and o.escopo = p_escopo
     and o.sistema = p_sistema and o.componente = p_componente
     and o.assinatura_norm = private.memoria_assinatura(p_assinatura) and o.estado = 'aberta'
   for update;
  if found then
    update public.memoria_ocorrencias o set contagem = o.contagem + 1, ultima_em = now(),
           versao = coalesce(p_versao, o.versao)
     where o.id = achado.id;
    return query select achado.id, achado.contagem + 1, false;
    return;
  end if;
  return query
  insert into public.memoria_ocorrencias as o (escopo, organization_id, sistema, componente, tipo_problema, titulo,
         assinatura_erro, descricao, contexto, versao, origem, origem_ref)
  values (p_escopo, p_org, p_sistema, p_componente, p_tipo_problema, p_titulo, p_assinatura, p_descricao, p_contexto,
          p_versao, p_origem, p_origem_ref)
  returning o.id, o.contagem, true;
end $$;
revoke execute on function public.memoria_registrar_ocorrencia(text, uuid, text, text, text, text, text, text, text, text, text, text) from public, anon;
grant execute on function public.memoria_registrar_ocorrencia(text, uuid, text, text, text, text, text, text, text, text, text, text) to authenticated, service_role;

-- -----------------------------------------------------------------------------
-- Motor de recuperação (determinístico). security invoker: as políticas de RLS valem, e o filtro
-- explícito por empresa impede misturar empresas mesmo para quem é membro de várias.
-- -----------------------------------------------------------------------------
create or replace function public.memoria_buscar(
  p_escopo text,
  p_org uuid,
  p_sistema text default null,
  p_componente text default null,
  p_tipo_problema text default null,
  p_assinatura text default null,
  p_texto text default null,
  p_versao text default null,
  p_contexto jsonb default null,
  p_incluir_nao_validadas boolean default false,
  p_incluir_nao_aplicaveis boolean default false,
  p_limite integer default 10)
returns table (
  id uuid, escopo text, organization_id uuid, sistema text, componente text, tipo_problema text,
  titulo text, problema text, sintomas text, causa_raiz text, solucao text, artefatos text[], versao_ref text,
  versao_min text, versao_max text, testes text, resultado text, limitacoes text,
  quando_reutilizar text, quando_nao_reutilizar text, condicoes jsonb, exclusoes jsonb,
  estado text, comprovada boolean, confianca text, aplicavel text, motivo_aplicabilidade text,
  evidencias jsonb, origem text, origem_ref text, criado_em timestamptz, validado_em timestamptz, revisao integer,
  versao_conteudo integer, pontuacao integer)
language plpgsql stable security invoker set search_path = '' as $$
declare
  assin text := nullif(private.memoria_assinatura(p_assinatura), '');
  consulta tsquery;
begin
  if p_escopo not in ('organizacao', 'plataforma') or (p_escopo = 'plataforma') <> (p_org is null) then
    raise exception 'memória: escopo e empresa não combinam' using errcode = '22023';
  end if;
  if p_texto is not null and btrim(p_texto) <> '' then
    consulta := plainto_tsquery('simple', p_texto);
  end if;
  return query
  with base as (
    select c.*,
      (c.estado = 'validada' and private.memoria_tem_validacao(c.id, c.validado_em)) as prova,
      case
        when p_versao is not null and c.versao_min is not null and private.memoria_versao_cmp(p_versao, c.versao_min) < 0 then 'nao'
        when p_versao is not null and c.versao_max is not null and private.memoria_versao_cmp(p_versao, c.versao_max) > 0 then 'nao'
        when p_contexto is not null and exists (select 1 from jsonb_array_elements(c.exclusoes) e where p_contexto @> e.value) then 'nao'
        when p_contexto is not null and not (p_contexto @> c.condicoes) then 'nao'
        when (p_versao is null and (c.versao_min is not null or c.versao_max is not null))
          or (p_contexto is null and (c.condicoes <> '{}'::jsonb or jsonb_array_length(c.exclusoes) > 0)) then 'indeterminada'
        else 'sim'
      end as aplic
    from public.memoria_correcoes c
    where c.escopo = p_escopo
      and c.organization_id is not distinct from p_org
      and c.estado not in ('rejeitada', 'substituida')
      and (p_sistema is null or c.sistema = p_sistema)
      and (p_componente is null or c.componente = p_componente)
      and (p_tipo_problema is null or c.tipo_problema = p_tipo_problema)
      and (assin is null or c.assinatura_norm = assin or (consulta is not null and c.busca @@ consulta))
      and (consulta is null or c.busca @@ consulta or (assin is not null and c.assinatura_norm = assin))
  )
  select b.id, b.escopo, b.organization_id, b.sistema, b.componente, b.tipo_problema,
    b.titulo, b.problema, b.sintomas, b.causa_raiz, b.solucao, b.artefatos, b.versao_ref,
    b.versao_min, b.versao_max, b.testes, b.resultado, b.limitacoes,
    b.quando_reutilizar, b.quando_nao_reutilizar, b.condicoes, b.exclusoes,
    b.estado, b.prova,
    case when b.prova then 'comprovada'
         when b.estado = 'validada' then 'contestada'
         else 'nao_validada' end,
    b.aplic,
    case b.aplic
      when 'nao' then 'versão ou contexto fora das condições de reutilização registradas'
      when 'indeterminada' then 'a busca não informou versão ou contexto para conferir as condições registradas'
      else 'versão e contexto dentro das condições registradas' end,
    coalesce((select jsonb_agg(jsonb_build_object('tipo', e.tipo, 'resultado', e.resultado, 'resumo', e.resumo,
                                                  'referencia', e.referencia, 'versao', e.versao, 'registrado_em', e.registrado_em,
                                                  'versao_conteudo', e.versao_conteudo, 'vigente', e.versao_conteudo = b.versao_conteudo,
                                                  'origem_registro', e.origem_registro)
                               order by e.registrado_em, e.id)
              from public.memoria_evidencias e where e.correcao_id = b.id), '[]'::jsonb),
    b.origem, b.origem_ref, b.criado_em, b.validado_em, b.revisao, b.versao_conteudo,
    ((case when assin is not null and b.assinatura_norm = assin then 100 else 0 end)
     + (case when p_componente is not null then 20 else 0 end)
     + (case when consulta is not null and b.busca @@ consulta then 10 else 0 end)
     + (case when b.prova then 50 else 0 end)
     + (case b.aplic when 'sim' then 30 when 'indeterminada' then 10 else 0 end))::integer
  from base b
  where (p_incluir_nao_validadas or b.prova)
    and (p_incluir_nao_aplicaveis or b.aplic <> 'nao')
  order by 35 desc, b.validado_em desc nulls last, b.id
  limit least(greatest(coalesce(p_limite, 10), 1), 50);
end $$;
revoke execute on function public.memoria_buscar(text, uuid, text, text, text, text, text, text, jsonb, boolean, boolean, integer) from public, anon;
grant execute on function public.memoria_buscar(text, uuid, text, text, text, text, text, text, jsonb, boolean, boolean, integer) to authenticated, service_role;
