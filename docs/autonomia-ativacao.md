# Central de Autonomia — ordem de ativação

Esta ordem é obrigatória. O código novo depende das colunas da migração
`20261216000200_ops_seguranca.sql`; se o merge vier antes, a checagem `ops.esquema`
abre a ocorrência "Migração da Central pendente" e as investigações falham (nada é
publicado), mas os alertas da Central ficam degradados até a migração entrar.

## 1. Aplicar a migração (antes do merge)

- `supabase/migrations/20261216000200_ops_seguranca.sql` — só acrescenta colunas,
  afrouxa dois NOT NULL e amplia um CHECK. Compatível com o código atual da main
  (que continua gravando `callback_hash`).
- Conferir depois de aplicar:
  - `select column_name from information_schema.columns where table_name='ops_investigations' and column_name in ('task','tested_sha','gh_run_id','publish_status','publish_run_id','rollback_status','rollback_run_id','ensaio');` → 8 linhas
  - `select rehearsal_until from public.ops_settings;` → 1 linha (nula)
  - `select count(*) from public.ops_investigations;` → mesmo número de antes

- A migração é idempotente (pode rodar de novo se parar no meio) e usa `lock_timeout = 5s`.
  Ensaio completo dela: `node tests/seguranca/migration_ops_test.mjs` (parte do esquema igual ao da produção).
- Reversão, se precisar: `supabase/rollback/20261216000200_ops_seguranca_down.sql` (manual, transacional;
  primeiro reverta o código).

## 2. Merge do PR #1 (só depois do passo 1)

- Pela interface do GitHub, com o check `testes` verde. A proteção da main exige PR e CI.
- Conferir no deploy da Vercel: aba Configuração da Central abre normalmente
  (se aparecer "A configuração da Central não pôde ser carregada", parar e verificar o passo 1).

## 3. Tokens (feitos por você, nunca pelo agente)

| Onde | Nome | Permissão |
|---|---|---|
| Vercel (Production) | `OPS_GITHUB_TOKEN` | fine-grained, só `Nexo-CRM`, **Actions: Read and write** (Metadata: Read automático). Nada mais. |
| GitHub → Secrets | `CLAUDE_CODE_OAUTH_TOKEN` | gerado com `claude setup-token` |
| Vercel (opcional) | `OPS_ALERT_PHONE_EMERGENCIA` | número que recebe o alerta quando a configuração da Central não carrega |

No GitHub → Settings → Actions → General: "Allow GitHub Actions to create and approve pull
requests" precisa estar ligado para o workflow abrir o PR da correção (ele continua sem poder
aprovar nada: a main exige 0 aprovações, mas exige PR + CI).

Depois de criar o `OPS_GITHUB_TOKEN`: Central → Configuração → **Verificar permissões do token**.
Tem que dar "OK: só dispara workflows". O monitor repete essa verificação (no máximo 1x por hora)
e abre ocorrência crítica se o token ganhar Contents, Pull requests, Administration, Secrets etc.

Recomendado em GitHub → Settings → Actions → General → "Fork pull request workflows":
**Require approval for all external contributors** (um PR de fora não roda workflow — e não gera
check "testes" — sem você aprovar).

## 4. Ensaio

Aba Configuração → "Ensaio" → seguir a ocorrência até o PR, aprovar (o `ops-publicar`
publica), depois "Solicitar reversão" → "Confirmar publicação da reversão".

## Quem pode o quê

| Componente | Credencial | Pode | Não pode |
|---|---|---|---|
| Central (Vercel) | `OPS_GITHUB_TOKEN` (Actions RW) | disparar `ops-autofix`, `ops-publicar`, `ops-rollback` na main, só com o ID | ler/escrever código, abrir/mesclar PR, mexer na proteção |
| `ops-autofix` / inicio | OIDC | pegar a tarefa no portão | escrever no repositório |
| `ops-autofix` / investigar | token da IA, contents read | ler e editar arquivos no runner | executar código, rede, segredos de produção |
| `ops-autofix` / validar | contents read | rodar testes do patch | qualquer escrita, qualquer segredo |
| `ops-autofix` / publicar | GITHUB_TOKEN contents/PR/actions write + OIDC | abrir branch `autofix/*`, PR e disparar a CI | merge (a política proíbe; e a main exige PR + CI) |
| `ops-publicar` | GITHUB_TOKEN contents/PR write + OIDC | merge do PR aprovado, preso ao SHA testado | push direto, merge sem CI, administração |
| `ops-rollback` | GITHUB_TOKEN contents/PR/actions write + OIDC | branch `revert/*`, PR, CI, merge preso ao SHA | push direto, rodar sem a 2ª confirmação |
