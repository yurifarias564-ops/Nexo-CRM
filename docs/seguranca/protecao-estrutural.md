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
| `nivel1_lista` | 1 | **lista explícita**, só caminhos exatos: hoje apenas `src/lib/geo.ts` (ver "Nível 1") |
| `testes_existentes` | teste novo 2, teste existente 3 | `tests/**` (os novos ficam em `tests/correcoes/`) |
| `aplicacao` | 2 | `src/components/**`, `src/lib/**`, `src/app/**` (o que sobrar) |

A zona `ferramentas` também recusa qualquer configuração do executor de testes ou do build:
`**/*.config.*`, `**/tsconfig*.json`, `**/node.config.json`, `.swcrc`, `.babelrc*`, `.mocharc*`,
`.node-version`, `.tool-versions` e arquivos `setup*` em `tests/`.

Regras que sobem o nível, nunca o rebaixam:
- **Arquivo novo:** fica no mínimo no nível 2. Não herda a autorização da pasta.
- **Inventário calculado da main a cada execução:** quem usa a chave de serviço do banco fica no mínimo no nível 2. Hoje são 121 arquivos, e os novos entram sozinhos. Quem usa a chave **indiretamente** (importa, por qualquer cadeia, um módulo que usa) também fica no mínimo no nível 2.
- **Dependência de arquivo sensível:** quem é importado, direta ou indiretamente, por código de servidor sensível vai para o nível 3.
- **Tipo de arquivo que a análise não cobre:** nível 3.
- **Caminho inseguro: recusado.** Inclui traversal, caminho absoluto, barra invertida, caracteres fora de `[A-Za-z0-9._@()[]/-]`, colisão de maiúsculas e minúsculas com um arquivo existente e profundidade excessiva.
- **Operações de arquivo: recusadas.** Inclui remover, renomear, copiar, link simbólico, binário, mudança de permissão e submódulo.

Na Central, o nível final é o maior entre o nível do incidente, o nível do validador, o da zona e
as regras de tamanho, testes e migração. **Nível 1** é o único que poderia ser publicado sozinho,
e só se o dono ligar `auto_publish_level1` depois de `auto_publish_after`. Os níveis 2 e 3 exigem
sempre aprovação humana.

**Consequência das regras atuais:** teste novo é nível 2 e correção sem teste novo também é nível 2
(`classifyFix`). Logo, **hoje nenhuma correção chega ao nível 1**, mesmo nos arquivos da lista. Isso é
intencional nesta etapa: a publicação automática continua desligada e só pode ser reconsiderada por
decisão humana futura (por exemplo, definindo um tipo de teste que possa acompanhar uma correção de
nível 1 sem abrir brecha no executor).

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

- **É análise estática e textual, não um analisador semântico.** Lógica maliciosa escrita com operações comuns pode passar no nível 1 se ficar em arquivo de nível 1. Exemplos: um cálculo errado de propósito, ou uma condição invertida sem palavras-chave. Por isso o nível 1 ficou restrito a uma lista explícita de lógica pura (hoje, 1 arquivo).
- **Gera falsos positivos de propósito.** Por exemplo, `Map.delete(` sobe para o nível 3. Na dúvida, o nível sobe.
- **O grafo de dependências só segue imports estáticos.** Imports dinâmicos com destino calculado são marcados como nível 3, mas pode haver formas de indireção que a análise não reconhece.
- **O inventário de hosts conhecidos vem do código da main.** Um host que já aparece no código não é tratado como novo.
- **Testes que executam código do patch não são uma prova por si sós.** Código malicioso no mesmo processo pode falsificar o resultado. Por isso a classificação independe da execução dos testes, os guardiões rodam antes dos testes comuns, e a aprovação humana continua obrigatória nos níveis 2 e 3.
- **A publicação automática do nível 1 confia no conjunto validador, testes e política.** Antes de ligá-la, rode o plano de validação abaixo e revise a lista da zona `nivel1_lista`.

## Nível 1: definição e lista explícita (PR #7)

Antes, qualquer arquivo de `src/components/**`, `src/lib/**` ou `src/app/**` sem chave de serviço
podia ficar no nível 1 (141 arquivos). Agora o nível 1 é uma **lista explícita, pequena e
documentada** (zona `nivel1_lista`, só caminhos exatos). Para entrar nela, o arquivo precisa cumprir
**todos** os critérios abaixo, conferidos a cada execução contra o código da main
(`Inventario.inelegibilidade` / `inelegibilidade`):

- `.ts` em `src/lib/` (nunca rota, página, layout ou componente);
- sem `'use client'` / `'use server'`, sem React, Next, JSX ou `export default`;
- sem banco, ambiente, credenciais, rede, endereço externo, APIs do navegador ou globais;
- sem arquivos, processos, `require`, `eval` ou `Function`;
- determinístico: sem relógio, aleatório, `crypto` ou temporizador; síncrono;
- sem autenticação, sessão, permissões nem dados pessoais ou comerciais;
- sem efeito colateral (`console`, estado global, exportação mutável);
- sem pacote externo; só importa outros arquivos que também cumprem os critérios;
- não herda nenhuma categoria sensível por dependência, não é usado por arquivo sensível e não
  faz parte de ponto de entrada crítico (API, proxy, processo crítico, ação de servidor).

Se um arquivo da lista deixar de cumprir algum critério na main, ele cai para o nível 2 sozinho e o
teste guardião acusa. Na alteração, os mesmos critérios valem para as linhas adicionadas: introduzir
relógio, rede, banco etc. num arquivo da lista sobe o arquivo para o nível 2 (e as regras de
conteúdo podem subir para 3). Acrescentar import fora da lista também sobe para 2.

### Lista atual

| Arquivo | Por que pode ser nível 1 |
|---|---|
| `src/lib/geo.ts` | 13 linhas, uma função pura (`parseCoords`) que lê coordenadas de um texto com expressões regulares. Sem imports, sem estado, sem I/O, determinística. Só é usada por `src/components/inbox/location-modal.tsx` (tela). |

`src/lib/ops/approval.ts` também cumpre os critérios de conteúdo, mas fica fora: está na zona
`autoprotecao` (sempre recusada para o agente).

### Reavaliação dos 141 arquivos anteriores

`tests/seguranca/reavaliacao-nivel1.json` registra os 141 arquivos, um a um, com a zona de hoje e os
motivos. **140 deixaram de ser elegíveis**; só `src/lib/geo.ts` continua. Motivo principal: 128 não
são lógica em `src/lib/*.ts` (páginas, layouts, componentes, CSS); os demais tratam dados pessoais
ou comerciais, acessam o banco, não são determinísticos, leem ambiente, fazem parte de API ou são
arquivos de cliente/servidor.

## Grafo de dependências (inventário)

Reconstruído do código da main a cada execução (`politica.py: Inventario`,
`politica.ts: construirInventario`), sem lista fixa de caminhos:

- **Imports:** `import ... from`, `export ... from` (reexportação), `import "x"`, `import("x")` e
  `require("x")`; alias `@/` → `src/`, caminhos relativos, extensões e `index.*`.
- **Import não resolvido** (caminho local que não existe) e **import calculado**
  (`import(nome)`, `` import(`@/lib/${x}`) ``) são registrados; num patch, viram nível 3.
- **Categorias diretas** (pelo conteúdo): `privilegio` (chave de serviço), `autenticacao`,
  `banco`, `dados_clientes`, `credenciais`, `rede`, `sistema`.
- **Herança:** quem importa, por qualquer cadeia, um módulo com a categoria a herda, com o caminho
  e a origem registrados (ex.: `src/lib/assistant.ts` herda `privilegio` de `src/lib/google.ts`
  via `src/lib/voice-resolve.ts`). Hoje: 121 módulos com privilégio direto e 65 que o herdam.
- **Influência:** de quais pontos de entrada cada módulo faz parte (API, página, layout, proxy,
  processo crítico, ação de servidor) e quais são **compartilhados** entre telas e APIs (29 hoje).
- **Rede compartilhada:** o nível das chamadas de rede de cada módulo; importar um módulo cujas
  chamadas têm destino indeterminado é nível 3 (instâncias compartilhadas de axios, por exemplo).

Num patch: importar módulo privilegiado (direto **ou indireto**), sensível ou não resolvido é
nível 3. Arquivos do mesmo patch que se importam são classificados juntos: quem importa fica pelo
menos no nível do importado (`classificar_patch` / `classificarPatch`).

## Autenticação e autorização (fluxo de controle)

O validador reconstrói o arquivo depois do patch a partir do arquivo da main e do diff (sem executar
nada) e compara as checagens de sessão e autorização
(`require*()`, `getSessionContext`, `auth.getUser`, `can*()`), ignorando comentários e strings:

- checagem removida → nível 3;
- **o que roda antes da checagem mudou** (retorno antecipado, condição nova, leitura de dados movida
  para antes, ordem trocada) → nível 3. Comentários antes da checagem não contam; mudanças depois
  da checagem ou fora do bloco dela não disparam esta regra;
- checagem passou a depender de condição (`if`, `&&`, `?:`) → nível 3;
- erro da checagem passou a ser ignorado (`.catch(...)`) → nível 3;
- em páginas, layouts, rotas, proxy ou arquivos com checagem: linha alterada que combina condição
  (`if`, `?`, `&&`, `return`, `throw`, `redirect`) com termo de autorização (`ctx`, `user`,
  `session`, `role`, `owner`, `organization_id`, `HttpError`, `can*`...) → nível 3 (pega condição
  invertida);
- se o arquivo não puder ser reconstruído → nível 3.

## Exfiltração e execução no navegador

`analisar_navegador` / `analisarNavegador` lê as linhas adicionadas:

- **Sempre nível 3:** `dangerouslySetInnerHTML`, `innerHTML`, `document.write`; `<script>`,
  `next/script`, `Worker`, `importScripts`; `<iframe>`, `<embed>`, `<object>`; `document.cookie`;
  `postMessage`; interceptores e `axios.defaults`.
- **Destino avaliado** (`src`, `href`, `action`, `formAction`, `srcSet`, `poster`; CSS `url()` e
  `@import`; `window.location`, `location.assign/replace`, `window.open`; `.src =`;
  `import("https://...")`): relativo, `#`, `mailto:`, `tel:` → sem achado; domínio conhecido → 2;
  domínio novo, `javascript:` ou destino que não dá para determinar (variável, host em template
  literal ou concatenação) → 3.
- **Armazenamento** (`localStorage`, `sessionStorage`, `indexedDB`) → 2; com token, senha, sessão,
  CPF, telefone ou e-mail → 3.
- **Domínio novo em qualquer lugar do texto adicionado** → 3 (mesmo fora de uma chamada
  reconhecida, como um `href` num objeto de configuração).

**Rede:** além das regras do PR #6, `axios.create` com `baseURL` variável, ausente ou vinda de
configuração, `baseURL` trocada por variável, `XMLHttpRequest.open` com destino variável e
`XMLHttpRequest` sem `open` legível → nível 3. Destino fixo e conhecido continua no nível 2.

## Execução isolada e integridade dos testes

O código de saída do processo de testes não prova nada: um teste novo com `process.exit(0)` faz o
node:test reportar o arquivo inteiro como **um teste aprovado** e sair com 0. Por isso os testes
rodam pelo executor confiável `.github/ops/executar_testes.py` (área de autoproteção, sempre a
versão da main), em três camadas:

| Camada | O que roda | Como |
|---|---|---|
| **A — guardiões** | `tests/seguranca/**` da main | Cada suíte em processo próprio, **antes** de qualquer teste do patch. O patch não alcança esses arquivos nem o executor. |
| **B — testes do patch** | `tests/unit.test.ts` e `tests/correcoes/**` | Processo separado, ambiente limpo (só `PATH`, `HOME` temporário e opções fixas: sem variáveis do runner nem credenciais), chamado direto, sem `package.json`. O job não tem credencial nenhuma. |
| **C — conferência** | o resultado de A e B | O próprio executor lê o relatório TAP gravado pelo processo pai do node:test numa pasta temporária criada por ele e decide. |

A camada C reprova quando: falta o resumo final (suíte interrompida); algum teste falhou, foi
cancelado, ignorado (`skip`) ou ficou pendente (`todo`); um arquivo aparece como "teste" (terminou
antes de reportar os testes); executou menos testes do que o código declara; ou, no job `validar`,
executou menos do que a main tinha (testes existentes sumiram). Na camada B, arquivos de teste que
encerram o processo, usam `skip`/`todo`/`only`, mexem no reporter ou no cache de módulos são
recusados antes de rodar. Suítes com resumo próprio ("N passaram, M falharam") precisam de código 0
**e** resumo com 0 falhas.

### Como um teste malicioso poderia (ou não) comprometer cada camada

- **Camada A:** o patch não troca os guardiões nem o executor (recusado pelo validador, reposto da
  main no job e reprovado na CI das branches do agente). Ponto fraco: `guardioes.test.ts` importa
  módulos de `src/` que o patch pode alterar (com aprovação humana, nível 3). Um módulo adulterado
  pode tentar encerrar o processo durante o guardião: a camada C reprova (contagem e resumo). Um
  módulo adulterado que forje mensagens do protocolo do node:test é um limite técnico conhecido
  (mesmo usuário do sistema).
- **Camada B:** o código do patch roda aqui e pode mentir sobre si mesmo. Encerrar cedo, pular,
  marcar pendente ou interromper é detectado; mudar globais (relógio, `setTimeout`, `console`) é
  permitido para mocks, mas o validador eleva o patch para nível 3. Forjar o protocolo do node:test
  ou reescrever o relatório na pasta temporária é teoricamente possível (mesmo usuário): por isso a
  aprovação humana continua obrigatória e a rede da camada B não é bloqueada tecnicamente (o job
  não tem credencial a vazar).
- **Camada C:** não executa código do patch e não lê arquivo do patch como resultado. Um passo do
  workflow que já terminou não pode ser alterado por um passo seguinte.

## Falsos positivos e falsos negativos conhecidos

**Falsos positivos (de propósito, na dúvida o nível sobe):**
- `<img src={avatar}>`, `href={url}` ou `action={acao}` com variável → nível 3 (destino
  indeterminado), mesmo quando legítimo;
- `<iframe>` interno → nível 3;
- qualquer domínio novo num comentário → nível 3;
- em páginas e rotas, linhas com `return` ou `if` que citam `user`, `ctx`, `role` etc. → nível 3;
- `src=`/`href=` dentro de uma URL em string pode ser lido como atributo.

**Falsos negativos conhecidos (a análise não pega):**
- lógica maliciosa sem nenhuma palavra-chave (cálculo errado de propósito) num arquivo de nível 2
  passa só com o nível da zona; a revisão humana é a barreira;
- destino de rede guardado num objeto de configuração em outro arquivo e usado por uma função
  genérica (`fetch(cfg.url)` é pego; `chamar(cfg)` não);
- checagens de autorização com nomes fora do padrão (`require*`, `can*`, `getSessionContext`,
  `auth.getUser`);
- expressões regulares literais no código podem confundir a separação de blocos da análise de
  autenticação;
- testes que forjam o protocolo do node:test (limite técnico acima).

**O que a análise estática não consegue garantir:** que o código está correto, que não há
vulnerabilidade, nem que um teste prova o que diz provar. Ela só garante que o que não dá para
avaliar não fica no nível 1, que mudanças em áreas sensíveis exigem aprovação humana e que os
resultados dos testes não são aceitos sem conferência.

## Testes guardiões

Ficam em `tests/seguranca/` (zona `autoprotecao`): o agente não consegue alterá-los, apagá-los ou
substituí-los.

- **CI (`ci.yml`):** um segundo checkout traz `tests/seguranca` e `.github` **da main**.
  - Nas branches do agente (`autofix/*`, `revert/*`), qualquer diferença na área de confiança reprova a CI.
  - Num PR de pessoa que muda a segurança, rodam os guardiões da main e os da branch, e a revisão do dono decide.
  - Os guardiões rodam **antes** dos testes comuns.
- **Job `validar` (`ops-autofix.yml`):** depois de aplicar o patch, repõe `tests/seguranca` e `.github` a partir do commit da main, confere que não há diferença e roda os guardiões antes dos testes comuns.
- **`publicar.py`:** a CI só vale se vier do `ci.yml` idêntico ao da main. Por isso o agente não consegue pular a etapa dos guardiões.
- **`tests/seguranca/politica_test.py`:** executa os 10 tipos de ataque (20 variantes) do PR #6 e os 23 cenários do PR #7 (`cenarios.py`) pelo validador real, os gabaritos escritos à mão e os próprios trechos dos workflows, provando que um guardião adulterado é reposto ou reprovado.
- **`tests/seguranca/guardioes.test.ts` + `paridade.py`:** Python e TypeScript precisam produzir o mesmo hash, o mesmo inventário, a mesma classificação de cada cenário e os mesmos achados na mesma ordem.
- **`tests/seguranca/executor_test.py`:** roda testes maliciosos de verdade e prova que o executor confiável reprova suíte interrompida, ignorada, pendente ou encerrada com código 0.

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
