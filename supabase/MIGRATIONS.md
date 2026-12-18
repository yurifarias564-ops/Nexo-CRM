# Migrations: repositório × produção

Conferido em 18/12/2026, **somente leitura**, contra `supabase_migrations.schema_migrations` da produção.
O histórico da produção é a referência. Nada foi alterado nele.

## Como foi comparado
Cada migration foi normalizada (minúsculas, sem comentários `/* */` e `--`, sem espaços) e comparada por md5, dos dois lados.
Onde o hash não bateu, a comparação foi linha a linha.
O resultado está em `historico-producao.json` e é verificado pelo teste `migrations: repositório confere com o histórico registrado da produção` (`tests/unit.test.ts`).

## Resultado

| Situação | Qtde (versões da produção) |
|---|---|
| Conteúdo idêntico, só a versão (timestamp) do arquivo é diferente | 56 |
| Conteúdo idêntico, mesma versão | 1 (`fix_source_check_add_os`, restaurada neste PR) |
| Idêntico, mas **agrupado** (2 da produção → 1 arquivo) | 4 (2 arquivos) |
| Idêntico, mas **dividido** (1 da produção → vários arquivos) | 4 |
| Idêntico, **renomeado** | 2 (`instagram_provider`; `ops_seguranca`, que chega com o PR #1) |
| **Equivalente** (texto diferente, mesmo esquema) | 3 |
| Total | **70 de 70** |

Arquivos do repositório que **não** estão na produção: 1 (`drop_duplicate_index`, ver abaixo).

## As seis divergências da auditoria

| # | Divergência apontada | O que é de fato | Classificação | Ação |
|---|---|---|---|---|
| 1 | `branding_bucket` "aplicada fora do histórico" | Está no histórico: a produção criou o bucket **dentro** da migration `branding` (versão 20261025175513). O repositório separou em arquivo `@supabase-only` porque o Postgres dos testes não tem Storage. `branding` + `branding_bucket` = conteúdo idêntico | Dividida (legítima) | Nenhuma no SQL; registrada no mapa |
| 2 | `automation_media_bucket` "fora do histórico" | Dentro de `meetings_hours_reply_options` (20261031141522). `meetings` + `automation_media_bucket` = idêntico | Dividida + renomeada (legítima) | Idem |
| 3 | `ig_posts_bucket` "fora do histórico" | Dentro de `ig_flows` (20261115184519) | Dividida (legítima) | Idem |
| 4 | `ig_posts_cron` "fora do histórico" | Também dentro de `ig_flows`. `ig_flows` + `ig_posts_bucket` + `ig_posts_cron` = idêntico | Dividida (legítima) | Idem |
| 5 | `drop_duplicate_index` nunca aplicada | Confirmado: a produção ainda tem `activities_org_type_idx` e `activities_org_type_created_idx`, os dois idênticos | **Pendente de decisão** | **Não alterado.** Exige escolher entre aplicar na produção ou retirar do repositório (ver "Decisões pendentes") |
| 6 | `fix_source_check_add_os` só na produção | Confirmado: faltava no repositório. A produção tem 2 indicadores com `source = 'os_count'`; um banco montado só pelo repositório os recusaria | **Ausente no repositório** | **Restaurada** com a mesma versão e o mesmo conteúdo da produção + teste no banco |

### Outras diferenças encontradas (não estavam na auditoria)

| Produção | Repositório | Classificação |
|---|---|---|
| `perf_fk_indexes` + `perf_split_write_policies` | `perf.sql` | Agrupada, idêntica |
| `automation_graph` + `automation_graph_review` | `automation_graph.sql` | Agrupada, idêntica |
| `instagram_cols_portals` | `instagram_cols.sql` + `portals.sql` | Dividida, idêntica |
| `embedded_signup` | idem | Equivalente: produção usa `add column if not exists`, o repositório usa `add column` |
| `house_accounts` | idem | Equivalente: o repositório tem `drop trigger if exists` antes de recriar dois gatilhos |
| `ops` | idem | Equivalente: a produção tem uma linha a mais, só de **dado** (o telefone de alerta da Central em `ops_settings`). O repositório não guarda esse dado de propósito |
| `ops_seguranca` (20261218002224) | `20261216000200_ops_seguranca.sql` (PR #1, fora da main) | Renomeada, conteúdo idêntico |

## Regras a partir de agora
1. **Não editar migration já aplicada.** O teste reprova. Correção vira migration nova.
2. **Toda migration aplicada na produção entra no mapa** (`historico-producao.json`), com a versão real em que foi aplicada. O teste reprova arquivo sem registro.
3. **Não usar `supabase db push` nem `supabase migration repair` contra a produção.**
   - Como as versões dos arquivos diferem das versões aplicadas (56 casos), a CLI acharia que nada foi aplicado e tentaria rodar tudo de novo.
   - `repair` reescreve o histórico da produção, o que exige autorização específica.
4. **Montar um banco novo (Staging):** aplicar os arquivos de `supabase/migrations` **em ordem alfabética**, incluindo os `@supabase-only` (num Supabase real eles são obrigatórios). O teste garante que essa ordem segue a da produção.
5. **Reconferir com a produção (só leitura):** rodar a consulta abaixo e comparar com os hashes do mapa.

```sql
select version, name,
  md5(regexp_replace(regexp_replace(regexp_replace(lower(array_to_string(statements, E'\n')),
      '/\*.*?\*/', '', 'g'), '--[^\n]*', '', 'g'), '\s+', '', 'g')) as hash
from supabase_migrations.schema_migrations order by version;
```

## Decisões pendentes (exigem aprovação; nada foi feito)
- **`drop_duplicate_index`:** aplicar na produção (remove um índice duplicado; ganho pequeno de escrita e espaço) **ou** retirar o arquivo do repositório. Enquanto não houver decisão, um banco montado pelo repositório terá **um índice a menos** que a produção, sem efeito em funcionalidade.
- **Versões dos arquivos ≠ versões aplicadas:** manter como está, com o mapa e o teste (recomendado até o Staging existir), ou alinhar no futuro. Alinhar exige renomear arquivos (conflita com o PR #1) ou usar `migration repair`, que altera o histórico da produção.
- **PR #1:** quando for mesclado, o arquivo `20261216000200_ops_seguranca.sql` já está pré-registrado no mapa com o hash da produção. Nenhuma alteração extra é necessária.
