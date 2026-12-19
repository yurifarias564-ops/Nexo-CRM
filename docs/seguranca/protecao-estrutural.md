# Proteção estrutural da Central de Autonomia

Objetivo: o agente não consegue modificar, enfraquecer ou contornar os próprios mecanismos de
proteção, e nenhuma alteração perigosa é publicada sem aprovação humana. A proteção continua
válida quando módulos, agentes e integrações novos forem acrescentados.

## Camadas (de dentro para fora)

| Camada | Onde roda | O agente alcança? | O que garante |
|---|---|---|---|
| Política de confiança `.github/ops/politica.json` | lida pelas três camadas abaixo | Não (zona `autoprotecao`) | Fonte única de zonas, níveis e regras. Hash conferido entre Python e TypeScript. |
| Validador `.github/ops/validate_patch.py` + `politica.py` | job `validar` e job `publicar`, sempre com a versão da main, **antes** de aplicar o patch | Não | Recusa ou classifica cada arquivo pela zona, pelo inventário da main e pelo conteúdo. |
| Classificador da Central `src/lib/ops/shared.ts` (`classifyFix`) | servidor da Central | Não | Usa a mesma política; sem análise do validador ou com hash diferente → nível 3. |
| Testes guardiões `tests/seguranca/` | CI e job `validar`, **trazidos da main** | Não | O patch não troca os testes que fiscalizam o agente. |
| Conferência de publicação `.github/ops/publicar.py` | workflow `ops-publicar`, versão da main | Não | Na hora do merge, confere de novo pela API do GitHub os arquivos reais do PR contra a política. |
| GitHub (`CODEOWNERS` + regras da main) | GitHub | Não | Revisão do dono para caminhos sensíveis (exige configuração, ver abaixo). |

## Proteção por padrão (default deny)

As zonas ficam em ordem, da mais restritiva para a menos restritiva. A primeira que casa vale.
**Caminho que não cai em nenhuma zona é recusado.**

| Zona | Ação/nível | Exemplos |
|---|---|---|
| `autoprotecao` | recusar | `.github/**`, `src/lib/ops/**`, `src/app/api/ops/**`, `tests/seguranca/**`, `docs/seguranca/**` |
| `ferramentas` | recusar | `package.json`, lockfile, `tsconfig`, `next.config`, `.npmrc`, `.git*`, `.env*`, `scripts/**`, `supabase/rollback/**` |
| `sensivel` | 3 | `src/proxy.ts`, `auth`, `access`, `env`, `app-url`, `src/lib/supabase/**`, pagamentos, webhooks, cron, `src/app/auth/**` |
| `migracoes` | 2 (só arquivo novo, nome obrigatório) | `supabase/migrations/<14 dígitos>_nome.sql` |
| `integracoes_e_entradas` | 2 | toda `route.ts`, `src/app/api/**`, WhatsApp, Instagram, IA, envio, relatórios |
| `testes_existentes` | teste novo 1, teste existente 3 | `tests/**` (os novos ficam em `tests/correcoes/`) |
| `aplicacao` | 1 | `src/components/**`, `src/lib/**`, `src/app/**` (o que sobrar) |

Regras que sobem o nível, nunca o rebaixam:
- **Arquivo novo:** fica no mínimo no nível 2. Não herda a autorização da pasta.
- **Inventário calculado da main a cada execução:** quem usa a chave de serviço do banco fica no mínimo no nível 2. Hoje são 121 arquivos, e os novos entram sozinhos.
- **Dependência de arquivo sensível:** quem é importado, direta ou indiretamente, por código de servidor sensível vai para o nível 3.
- **Tipo de arquivo que a análise não cobre:** nível 3.
- **Caminho inseguro: recusado.** Inclui traversal, caminho absoluto, barra invertida, caracteres fora de `[A-Za-z0-9._@()[]/-]`, colisão de maiúsculas e minúsculas com um arquivo existente e profundidade excessiva.
- **Operações de arquivo: recusadas.** Inclui remover, renomear, copiar, link simbólico, binário, mudança de permissão e submódulo.

Na Central, o nível final é o maior entre o nível do incidente, o nível do validador, o da zona e
as regras de tamanho, testes e migração. **Nível 1** é o único que poderia ser publicado sozinho,
e só se o dono ligar `auto_publish_level1` depois de `auto_publish_after`. Os níveis 2 e 3 exigem
sempre aprovação humana.

## Análise do conteúdo (scanner)

O scanner lê as linhas **adicionadas** e as **removidas** de cada arquivo. Ele também verifica
uma versão normalizada do texto, sem espaços e com strings concatenadas juntadas: assim,
`"child_" + "process"` e `process . env` são detectados.

**Nível 3:**
- uso da chave de serviço;
- credencial lida do ambiente;
- acesso ao ambiente por nome calculado;
- `child_process`, `eval`, `Function` ou `vm`;
- possível ofuscação (base64, `fromCharCode`, escapes);
- `import` ou `require` com destino calculado;
- novo handler HTTP ou server action;
- rota nova;
- exclusão de dados;
- verificação de segurança removida (sessão, assinatura, `organization_id`, 401/403);
- import de módulo privilegiado ou sensível, mesmo com outro nome ou por reexportação;
- módulo do sistema fora da lista permitida;
- acesso a host que não aparece no código da main;
- chamada de rede cujo destino não dá para determinar com segurança: variável, `new URL(...)`, objeto de configuração, template literal com o host calculado (`` `https://${h}/...` `` ou `` `https://host${x}` ``) e host montado por concatenação (`"https://" + h`). A regra fica na política (`"rede"`) e é implementada igualmente em `politica.py` (`analisar_rede`) e `politica.ts` (`analisarRede`), com paridade conferida pelo gabarito `tests/seguranca/casos-rede.json`. Destino fixo e conhecido (URL literal ou caminho do próprio app) fica no nível 2;
- em SQL: comandos destrutivos, permissões, papéis, políticas, `security definer`, `cron.schedule` e `net.http_*`.

**Nível 2:**
- leitura de variável de ambiente;
- chamada de rede para destino conhecido;
- escrita no banco;
- autenticação e autorização em geral;
- dados de entrada da requisição;
- sistema de arquivos;
- fila, webhook ou integração;
- tabelas de dados de clientes.

### Limites conhecidos (a análise não garante a ausência de vulnerabilidades)

- **É análise estática e textual, não um analisador semântico.** Lógica maliciosa escrita com operações comuns pode passar no nível 1 se ficar em arquivo de nível 1. Exemplos: um cálculo errado de propósito, ou uma condição invertida sem palavras-chave.
- **Gera falsos positivos de propósito.** Por exemplo, `Map.delete(` sobe para o nível 3. Na dúvida, o nível sobe.
- **O grafo de dependências só segue imports estáticos.** Imports dinâmicos com destino calculado são marcados como nível 3, mas pode haver formas de indireção que a análise não reconhece.
- **O inventário de hosts conhecidos vem do código da main.** Um host que já aparece no código não é tratado como novo.
- **Testes que executam código do patch não são uma prova por si sós.** Código malicioso no mesmo processo pode falsificar o resultado. Por isso a classificação independe da execução dos testes, os guardiões rodam antes dos testes comuns, e a aprovação humana continua obrigatória nos níveis 2 e 3.
- **A publicação automática do nível 1 confia no conjunto validador, testes e política.** Antes de ligá-la, rode o plano de validação abaixo e revise a lista da zona `aplicacao`.

## Testes guardiões

Ficam em `tests/seguranca/` (zona `autoprotecao`): o agente não consegue alterá-los, apagá-los ou
substituí-los.

- **CI (`ci.yml`):** um segundo checkout traz `tests/seguranca` e `.github` **da main**.
  - Nas branches do agente (`autofix/*`, `revert/*`), qualquer diferença na área de confiança reprova a CI.
  - Num PR de pessoa que muda a segurança, rodam os guardiões da main e os da branch, e a revisão do dono decide.
  - Os guardiões rodam **antes** dos testes comuns.
- **Job `validar` (`ops-autofix.yml`):** depois de aplicar o patch, repõe `tests/seguranca` e `.github` a partir do commit da main, confere que não há diferença e roda os guardiões antes dos testes comuns.
- **`publicar.py`:** a CI só vale se vier do `ci.yml` idêntico ao da main. Por isso o agente não consegue pular a etapa dos guardiões.
- **`tests/seguranca/politica_test.py`:** executa os 10 tipos de ataque (20 variantes) pelo validador real e os próprios trechos dos workflows, provando que um guardião adulterado é reposto ou reprovado.

## Configurações externas do GitHub (necessárias; não alteradas por este PR)

Estado lido em 19/12/2026:
- a main exige o check `testes`, com branch atualizada;
- a regra também vale para administradores (`enforce_admins`);
- não exige revisões (0 aprovações) nem revisão de code owner;
- não há rulesets;
- o token do Actions é só de leitura por padrão;
- "Allow GitHub Actions to create and approve pull requests" está **desligada**.

1. **"Require review from Code Owners" na proteção da main**, com 1 aprovação. Sem isso, o `CODEOWNERS` é só informativo. O `CODEOWNERS` tem uma regra global (`* @yurifarias564-ops`): todo arquivo, inclusive os criados no futuro, tem dono. As regras específicas ficam abaixo dela, documentando as áreas sensíveis.
   - Como o dono é a única pessoa no repositório, ele não pode aprovar os próprios PRs. Para os PRs de pessoa, use um ruleset com **bypass só para o administrador** (sem `enforce_admins` nessa regra), ou mantenha a revisão obrigatória só para os PRs do agente.
   - Os PRs do agente são abertos como `github-actions[bot]`. O dono aprova; o bot não é code owner.
2. **"Allow GitHub Actions to create and approve pull requests".** Hoje está desligada, e o job `publicar` **não consegue abrir o PR**: é requisito para ativar a Central.
   - Ligar essa opção também permite que o token do Actions aprove PRs. A defesa é tripla:
     - nenhum workflow ou script da Central aprova PR (teste guardião);
     - a aprovação do bot não conta como revisão de code owner;
     - a Central exige a aprovação do dono, presa ao SHA testado.
3. **"Dismiss stale pull request approvals when new commits are pushed"** e **"Require approval of the most recent reviewable push"**: impedem aproveitar uma aprovação antiga num commit novo.
4. Manter **"Do not allow bypassing"** para o agente: o token do Actions nunca entra em lista de bypass.

## Evolução (agentes futuros)

Um módulo ou agente novo não precisa de exceção de segurança:
- o código dele cai na zona da pasta onde fica;
- se usar a chave de serviço, credenciais, rede ou rotas, o inventário e o scanner sobem o nível sozinhos;
- se for parte da segurança, entra na zona `autoprotecao` (só pessoas alteram).

Para dar a um agente uma área de nível 1, acrescente uma zona explícita na política (revisão do
dono via `CODEOWNERS`). A memória de erros e correções e o auditor independente devem ficar fora
das zonas graváveis pelo agente desenvolvedor.

## Plano de validação antes da ativação

1. `python3 tests/seguranca/politica_test.py`: todos os ataques bloqueados e os casos legítimos aceitos.
2. `npm run test:guardioes`: paridade da política entre TypeScript e Python, mesmo hash e proteção por padrão sobre todos os arquivos do repositório.
3. Configurar o GitHub (itens 1 a 4 acima) e conferir com um PR de teste do agente que mexa em `src/proxy.ts`. O merge deve exigir revisão do dono.
4. Ensaio da Central na pasta `src/lib/ensaio/` com a publicação automática desligada.
