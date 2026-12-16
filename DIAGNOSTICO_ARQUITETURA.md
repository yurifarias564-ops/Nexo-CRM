# Diagnóstico da arquitetura — Nexo CRM

Levantamento feito em 16/12/2026 a partir do código (`main` @ 8d2d628) e do banco de produção (Supabase `dlakphxtrmqbvtdohuqp`). Só o que existe de fato.

## 1. Tecnologias

| Camada | O que é usado |
|---|---|
| Aplicação | Next.js 16 (App Router), React 19, TypeScript, Tailwind 3, Zod 4 |
| Hospedagem | Vercel, região `gru1`, deploy automático a cada push na `main` (sem GitHub Actions no repositório) |
| Banco | Supabase Postgres (sa-east-1) com RLS em todas as tabelas; ~70 migrações em `supabase/migrations` |
| Agendamento | `pg_cron` + `pg_net` no Supabase chamando rotas `/api/cron/*` com segredo (`CRON_SECRET` via Vault) |
| Testes | `tests/unit.test.ts` (81 testes, `node:test` + tsx) e `tests/db.test.mjs` (259 verificações; PGlite roda as migrações reais) |
| IA | `src/lib/ai/llm.ts`: Gemini, Groq e Claude, chave por empresa (`ai_agent_secrets`) ou da plataforma (env) |

## 2. Estrutura de pastas

- `src/app/(app)/*` — telas do CRM (inbox, pipeline, leads, agente, automações, disparos, relatórios, time, parceiros, finanças…)
- `src/app/api/*` — ~40 grupos de rotas; `api/webhooks/*` recebe eventos externos; `api/cron/*` são os processos em segundo plano
- `src/lib/*` — regras de negócio (whatsapp, ai, automations, reports, payments, meta-ads, team-server, tracking…)
- `supabase/migrations` — schema completo; arquivos com `-- @supabase-only` (pg_cron/Vault) não rodam no teste

## 3. Banco de dados (tabelas com estado que pode falhar)

| Área | Tabela | Campos de falha |
|---|---|---|
| WhatsApp | `whatsapp_channels` | `status`, `last_error`, `next_retry_at`, `last_check_at` |
| Mensagens | `messages` | `status` (`pending/sent/delivered/read/failed/received`) |
| Agendadas | `scheduled_messages` | `status`, `attempts`, `last_error` |
| Disparos | `broadcasts`, `broadcast_recipients` | `status`, `error`, `next_send_at` |
| Automações | `automation_events`, `automation_runs` | `status`, `error` |
| Instagram | `ig_flows`, `ig_flow_runs` | `post_status`, `post_error`, `status`, `error` |
| IA | `ai_runs` | `status`, `error`, `ms` |
| Relatórios | `report_runs` | `status`, `error`, `attempts` |
| Meta Ads | `meta_events`, `meta_connections` | `status`, `attempts`, `next_attempt_at`, `last_error` |
| Crédito | `credit_checks` | `status`, `error` |
| Pagamentos | `pix_charges`, `payouts`, `org_payment_accounts`, `subscriptions` | `status` |
| Ligações | `wa_calls` | `status`, `error` |
| Auditoria | `platform_audit`, `activities`, `webhook_events`, `webhook_samples` | — |

## 4. Integrações externas

Z-API, Evolution API e Meta Cloud API (WhatsApp); Instagram Graph; Meta Ads (pixel/insights); Asaas (assinatura, Pix, split); Google (Agenda); OLX; VoIP (api4com/JsSIP); Gemini/Groq/Anthropic/OpenAI; API da Vercel (domínios).

## 5. Autenticação e permissões

Supabase Auth. Papéis por empresa: `owner`, `admin`, `agent` (`member_role`). `requireApiContext({ manage })` protege rotas de gestão. Dono da plataforma: função `is_house()` + `requireHouse()` (tela Parceiros). Webhooks validam segredo por canal; crons validam `CRON_SECRET`.

## 6. Processos em segundo plano (pg_cron)

| Job | Frequência | Rota | O que faz |
|---|---|---|---|
| `nexo-whatsapp-watch` | 1 min | `/api/cron/whatsapp-watch` | vigia dos canais, fotos, eventos Meta Ads, cobrança de parceiros, tokens do Instagram, Pix, resumo de crédito, **automações** |
| `nexo-scheduled-messages` | 1 min | `/api/cron/scheduled-messages` | mensagens agendadas |
| `nexo-broadcasts` | 1 min | `/api/cron/broadcasts` | disparos |
| `nexo-ig-posts` | 1 min | `/api/cron/ig-posts` | posts agendados do Instagram |
| `nexo-ai-reader` | 1 min (só se houver vencida) | `/api/cron/ai-reader` | leitura automática de conversas |
| `nexo-monthly-reports` | 1 h | `/api/cron/reports` | relatório mensal |

Últimas 24 h: 7.224 execuções, todas `succeeded`; últimas 6 h de respostas HTTP: 360 de 360 com status 200.

## 7. Logs, testes e monitoramento que já existem

- **Logs**: só `console.error` (179 chamadas em 77 arquivos), que vão para os logs da Vercel e somem. **Não há tabela de erros**: hoje um erro de cron ou webhook não deixa rastro consultável.
- **Rastros parciais**: `ai_runs`, `automation_runs`, `report_runs`, `ig_flow_runs`, `meta_events` e `scheduled_messages` guardam status/erro por execução.
- **Vigia existente**: `src/lib/whatsapp/watchdog.ts` reconecta canais QR, mas não avisa ninguém.
- **Testes**: rodam só localmente; não há CI no GitHub.

## 8. Situação atual (16/12/2026)

- 2 canais conectados; 1 com erro ativo: **renovação do token do Instagram falhando** (`Error validating access token`).
- Mensagens enviadas nos últimos 7 dias: 716, nenhuma `failed`.
- Leitura automática de conversas: nenhuma empresa ligou ainda (0 execuções).

## 9. Pontos críticos

1. **Cron único sobrecarregado**: `whatsapp-watch` faz 9 tarefas em sequência num limite de 120 s; uma tarefa lenta atrasa as automações.
2. **Erros invisíveis**: sem registro persistente, falhas de webhook (entrada de mensagens) só aparecem quando o vendedor reclama.
3. **pg_cron "succeeded" ≠ rota funcionando**: o job só enfileira o HTTP; o resultado real fica em `net._http_response` por 6 h.
4. **Dependência de tokens externos** (Instagram, Meta, Google, OLX) que expiram sem aviso a ninguém.
5. **Sem CI**: um push quebrado vai direto para produção (a Vercel só barra erro de build).
6. **Pagamentos (Asaas/Pix)** e **autenticação** são áreas onde qualquer correção automática exige aprovação humana.
