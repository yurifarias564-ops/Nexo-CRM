-- Leitura automática de conversas: a IA lê as conversas de cada lead, coloca tags
-- (anúncio, indicação, negociação, ficha, venda, perdido) e move para a etapa certa.

create table public.ai_reader_settings (
  organization_id uuid primary key references public.organizations (id) on delete cascade,
  enabled boolean not null default false,
  provider text not null default 'gemini' check (provider in ('gemini', 'groq', 'claude')),
  model text check (model is null or char_length(model) <= 80),
  -- minutos sem mensagem nova para a IA agir (mover etapa)
  idle_minutes integer not null default 30 check (idle_minutes between 5 and 1440),
  rules jsonb not null default '{}'::jsonb,
  updated_by uuid references auth.users (id) on delete set null,
  updated_at timestamptz not null default now()
);
alter table public.ai_reader_settings enable row level security;
create policy ai_reader_settings_select on public.ai_reader_settings for select to authenticated
  using ((select private.can_access(organization_id)));

-- Quando a conversa deve ser lida (última mensagem + tempo de espera) e quando foi lida
alter table public.conversations
  add column reader_due_at timestamptz,
  add column reader_read_at timestamptz;
create index conversations_reader_due_idx on public.conversations (reader_due_at) where reader_due_at is not null;

-- Última leitura da IA no lead (aparece na ficha)
alter table public.leads
  add column ai_reader_situation text check (ai_reader_situation is null or char_length(ai_reader_situation) <= 40),
  add column ai_reader_reason text check (ai_reader_reason is null or char_length(ai_reader_reason) <= 500),
  add column ai_reader_at timestamptz;
