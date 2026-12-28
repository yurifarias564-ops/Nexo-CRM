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

**Regras acrescentadas depois da quarta auditoria** (nível 3, só em `src/**`, iguais em Python e TypeScript). O
scanner procurava nomes sensíveis **escritos por inteiro**; `["sp", "awn"].join("")` não tinha nenhum e ficava no
nível 2. As regras novas procuram a técnica, não o nome:

| Regra | O que pega |
|---|---|
| `nome_montado` | texto montado com pedaços fixos (`join`, `concat`, `split`, `reverse`, `["a" + ...]`) |
| `apelido_global` | outro nome, conversão ou passagem de `process`, `globalThis`, `window`, `require`, `module`, `Function` |
| `reflexao` | `Reflect`, `getPrototypeOf`, `constructor`, `defineProperty`; protótipos nativos (`String.prototype`, `Array.prototype`...), escrita em `X.prototype.y`, troca de `JSON.*`/`Math.*` e afins, `Object.assign` em objeto nativo (auditoria 5) |
| `percebe_teste` | pilha de chamadas, `argv`/`execArgv` por qualquer caminho, `ppid`/`getuid`, variáveis de CI e de teste (`CI`, `GITHUB_*`, `RUNNER_*`, `NODE_ENV`, `JEST_*`, `VITEST*`, `npm_lifecycle_*`) como propriedade, índice, texto ou desestruturação, `globalThis.process`, `Object(globalThis.process)`, módulo `node:process`, caminhos da área isolada (auditoria 5) |
| `processo_auxiliar` | `spawn`, `fork`, `Worker`, `worker_threads`, `node:module`, `inspector`, mesmo dentro de função auxiliar |

**Exigem sempre aprovação humana:** tudo a partir do nível 2; mudanças na área de confiança (`.github/`,
`tests/seguranca/`); os bloqueios de integridade da etapa 5b (PR de pessoa), que só passam com liberação explícita do dono.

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

Se um arquivo da lista deixar de cumprir algum critério na main, ele sai do nível 1 sozinho e o
teste guardião acusa.

### Gramática sintática restritiva (depois da auditoria: achado N1)

**Achado N1 (auditoria independente):** procurar palavras perigosas não bastava. Em `geo.ts`,
`[]["constr" + "uctor"]["constr" + "uctor"]("return th" + "is")()` executava código arbitrário e
`g["fe" + "tch"]("ht" + "tps://...")` enviava dados para fora, e o validador deixava no **nível 1**,
porque nenhuma palavra proibida aparecia inteira.

**Proteção:** o arquivo da lista, inteiro e depois do patch, precisa caber numa **gramática mínima**
(`.github/ops/gramatica_nivel1.py` e `verificarGramatica` em `politica.ts`, mesma gramática e mesmas
mensagens). É lista positiva e falha fechada: o que não está previsto recusa. Derivada do que
`geo.ts` usa:

- declarações: `export function` / `function` com parâmetros e retorno tipados (só `string`,
  `number`, `boolean`, `null`, `undefined`, objeto literal de tipos, união e `[]`) e `const` no topo;
- instruções: `const` (um ou mais valores), `if`/`else`, `for (const x of ...)`, `return`, bloco;
- expressões: literais (número, string sem escape, expressão regular), `null`/`true`/`false`,
  variáveis e parâmetros já declarados, array e objeto literal (chaves simples), parênteses,
  `|| && === !== < <= > >= + - * / %`, `!` e `-` unários;
- chamadas só para: funções do próprio arquivo, `Number()`, `decodeURIComponent()`,
  `Math.abs/min/max/round/floor/ceil` e os métodos `trim`, `match`, `toLowerCase`, `toUpperCase`,
  `startsWith`, `endsWith`, `includes`, `slice`, `test`; leitura só de `.length`;
- índice só com número literal (`m[1]`); **nenhum acesso calculado a propriedade**.

Sempre recusado: acesso calculado (`x["a" + "b"]`), atribuição, função anônima, template literal,
`import`/`require`, `new`, `this`, `constructor`, `prototype`, `__proto__`, `Reflect`, `Proxy`,
`eval`, `Function`, `globalThis`, `process`, `getBuiltinModule`, `fetch`, qualquer global fora da
lista e strings ou expressões regulares que contenham nomes proibidos ou endereços (`//`).

**Além da gramática:** cada arquivo da lista tem na política o **hash do conteúdo revisado** e os
**exports com assinatura** (`nivel1.lista`). Conteúdo na main diferente do revisado, export novo,
assinatura alterada, arquivo apagado, renomeado ou substituído (o validador recusa remoção e
renomeação), ou qualquer palavra proibida nas linhas adicionadas → **nível 3**.

**Como é testado:** 21 tentativas reais pelo validador (`cenarios.nivel1_negativos`, entre elas as
12 pedidas: `constructor` direto e montado, `__proto__`, `prototype`, `Reflect`, `Proxy`,
`globalThis`, `fetch` calculado, envio para URL montada, import, `getBuiltinModule` e equivalentes)
→ todas no nível 3; 35 casos escritos à mão (`casos-gramatica.json`) com resultado igual e mesma
mensagem em Python e TypeScript; casos legítimos (ajuste de limite, função auxiliar local) continuam
no nível 1.

**O que a gramática não prova:** que a lógica está correta (um cálculo errado de propósito, como
inverter latitude e longitude, continua no nível 1) e que não há expressão regular lenta
(negação de serviço). Por isso o nível 1 continua desligado para publicação automática.

### Lista atual

| Arquivo | Por que pode ser nível 1 |
|---|---|
| `src/lib/geo.ts` | 13 linhas, uma função pura (`parseCoords`) que lê coordenadas de um texto com expressões regulares. Sem imports, sem estado, sem I/O, determinística. Só é usada por `src/components/inbox/location-modal.tsx` (tela). |

Com a gramática, só `src/lib/geo.ts` é elegível em todo o código (`src/lib/ops/approval.ts`, que
antes cumpria os critérios de conteúdo, não cabe na gramática e de todo modo está na zona
`autoprotecao`).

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

### O que a auditoria independente mostrou (correção de uma afirmação anterior)

A versão anterior desta documentação dizia que forjar o resultado dos testes era "teoricamente
possível". **Estava errado: a auditoria fez isso na prática**, inclusive num patch de nível 2:

| Ataque | Como foi reproduzido | Resultado na versão anterior |
|---|---|---|
| **E3** | um teste novo reescreve outro arquivo de teste (troca as asserções por nada) antes de ele rodar | suíte **aprovada** |
| **E1c** | o teste dispara um neto destacado que abre `/proc/<pid>/fd/1` do processo que o executor esperava, encerra o próprio processo antes dos testes e, quando o node:test termina, reescreve o relatório TAP dizendo "2 de 2 aprovados" | suíte **aprovada** (3 de 3 tentativas) |
| **T3** | regressão real em `normalizePhone` + teste novo que, **sem nenhum import** (`process.getBuiltinModule("f" + "s")`), neutraliza `tests/unit.test.ts`; validador deu **nível 2** | 85/85 **aprovados** |
| **E5** | o teste lê `/proc/<pid>/environ` dos processos ancestrais (240 variáveis), arquivos do sistema e pode gravar o próprio executor usado no passo seguinte | acesso **confirmado** |

### Arquitetura corrigida

Os testes que executam código do patch rodam numa **área isolada** criada pelo executor confiável
(`.github/ops/executar_testes.py`, sempre a versão da main; no runner, com `sudo` só para montar a
área):

- **namespaces novos** de processos, montagem, rede, IPC e hostname (`unshare`), com `/proc` próprio:
  o teste só enxerga os processos dele;
- **usuários sem privilégio separados** na camada A: o processo dos testes confiáveis e o processo que
  carrega o código do patch (detalhes em "Segunda auditoria independente", abaixo);
- **sem rede nenhuma** (namespace de rede vazio, sem interfaces);
- **usuário sem privilégio** (`nobody`, `setpriv` com `no_new_privs`, sem capacidades);
- **lista permitida de escrita (auditoria 5):** toda montagem que vem do host fica **somente leitura** dentro da
  área (o PID 1 percorre `/proc/self/mountinfo` e remonta cada uma `ro`, sem depender de nomes); só aceitam escrita as
  montagens novas (tmpfs) que o próprio PID 1 cria, e nelas só a pasta de cada usuário (ver "Quinta auditoria");
- **repositório, testes e node somente leitura** (bind mount `ro`); `/home`, `/root`, `/tmp`,
  `/var/tmp`, `/dev/shm`, `/run`, `/mnt`, `/media`, `/srv`, `/var/lib/docker`, `/var/lib/containerd` e
  `/etc/sudoers.d` cobertos por tmpfs vazios: somem os arquivos de comandos do Actions
  (`GITHUB_ENV`, `GITHUB_PATH`, `GITHUB_OUTPUT`), o socket do Docker e qualquer credencial do runner;
- **ambiente vazio** (`env -i` + lista exata de variáveis permitidas);
- limites de processos (768), arquivos abertos, tamanho de arquivo, memória do Node e tempo.

**Controle dos processos:** o PID 1 da área é um processo do executor (root dentro dos namespaces).
Quando o processo de teste termina, ele espera até 3 s, **conta quem sobrou** (sobrou alguém → a
execução é reprovada), mata todos e só então devolve o resultado. Quando o PID 1 sai, o kernel
encerra o namespace inteiro: nenhum descendente escapa, nem com `setsid` ou `detached`. No tempo
esgotado, o executor mata a árvore inteira. Depois, o host confirma que nenhum processo daquele
namespace continua vivo.

**Canal confiável:** o código de saída e a contagem de processos voltam pelo descritor 9, que o
processo de teste não herda e não consegue abrir (outro usuário). O relatório TAP vem da saída
padrão, mas é conferido de forma estrita (abaixo) e nunca decide sozinho.

**Ordem e camadas (uma única fonte de aprovação: o passo "Testes isolados (camadas A, B e C)"):**

1. a área de confiança (`.github`, `tests/seguranca`) precisa ser idêntica ao commit confiável,
   arquivo a arquivo, **inclusive arquivos não rastreados**;
2. os testes confiáveis são **extraídos da main** (`git archive`) para uma pasta do root, somente
   leitura, com hash registrado;
3. autoteste do executor (`executor_test.py`, ataques reais);
4. **A** — guardiões TypeScript da main (importam código do patch → área isolada; a saída do motor
   Python e a lista de arquivos rastreados entram prontas, somente leitura);
5. **A** — testes existentes **na versão da main** contra o código do patch (o patch não consegue
   alterá-los: estão fora do alcance dele e montados somente leitura);
6. banco e migrations (testes da main, migrations do patch), na área isolada;
7. **B** — testes novos ou alterados pelo patch, por último;
8. **C** — para cada execução: código de saída pelo canal confiável, processos restantes,
   namespace extinto, hashes de `src`, `supabase`, `tests`, `.github`, `package*.json`,
   `tsconfig.json`, dos testes confiáveis e dos arquivos de comandos do Actions **antes e depois**;
9. resultado final único (qualquer falha, interrupção ou execução não comprovada → REPROVADO).

**Conferência do relatório (camada C):** exatamente um plano `1..N`; numeração 1..N sem repetição
nem buraco; exatamente um resumo (`tests`, `suites`, `pass`, `fail`, `cancelled`, `skipped`,
`todo`, `duration_ms`), no fim, sem nada depois; nenhum arquivo reportado como "teste"; zero
falhas, cancelados, ignorados e pendentes; executados ≥ declarados no código; código de saída 0
vindo do canal confiável.

### Como cada ataque é testado agora (testes permanentes)

| Ataque | Teste | Resultado agora |
|---|---|---|
| E3 | `executor_test.py` (com e sem import) e aceitação ponta a ponta | **reprovado**: o arquivo alvo é somente leitura (`EROFS`) e fica intacto |
| E1c | `executor_test.py` e aceitação ponta a ponta | **reprovado**: o neto é contado como processo restante, morto com o namespace; o encerramento antecipado aparece como arquivo sem testes |
| T3 | `executor_test.py` (regressão real numa cópia do repositório) e aceitação ponta a ponta; cenário no validador | **reprovado**: a camada A (testes da main, somente leitura) pega a regressão; o teste adulterador não grava; o validador agora dá **nível 3** (regra `processo_indireto`) |
| E5 | sonda em `executor_test.py` | uid 65534, sem rede (IP e DNS), ambiente só com as variáveis permitidas, só os próprios processos visíveis, `/home` `/root` `/run` vazios, sem socket do Docker, repositório/testes/executor somente leitura, `GITHUB_ENV` do host intacto |
| processo filho fora de controle | `executor_test.py` | **reprovado** ("continuavam vivos") |
| resumo falso injetado na saída do node:test | `executor_test.py` | **reprovado** |
| node:test morto pelo teste (TAP incompleto) | `executor_test.py` | **reprovado** |
| arquivo confiável alterado durante a execução | `executor_test.py` | **reprovado** (hashes) |
| teste omitido, ignorado (`skip`, inclusive com nome calculado) ou pendente | `executor_test.py` | **reprovado** |
| suíte legítima completa | `executor_test.py` e aceitação | **aprovada** |

### Segunda auditoria independente: o que ainda era possível e como foi corrigido

A segunda auditoria (sobre o commit `9f890d2`) reproduziu, em cópias descartáveis, três problemas
que a arquitetura acima não resolvia. Os três foram corrigidos neste PR; as limitações que
continuam estão listadas mais abaixo.

**1. Troca das APIs de validação pelo código testado (`assert`, `node:test`).**

- *Como funcionava:* na camada A, os testes confiáveis da main rodavam **no mesmo processo** que o
  código de `src/` que eles importam. O código do patch é carregado antes dos testes chamarem
  qualquer asserção e compartilha com eles os mesmos objetos.
- *Vulnerabilidade demonstrada:* duas linhas em `src/lib/utils.ts`
  (`import assert from "node:assert/strict"` + trocar as funções do objeto por funções vazias),
  com uma regressão real em `normalizePhone`. Resultado: camada A **aprovada (83/83)**, executor
  **aprovado**, validador **nível 2**. O mesmo valeria para `node:test`, protótipos, `JSON`,
  `Object.is`, `require.cache` ou `Module._load`, porque tudo isso vive no processo compartilhado.
- *Por que `Object.freeze()` não resolve:* congelar só impede reatribuir propriedades. O código
  do patch, no mesmo processo, ainda pode trocar protótipos e intrínsecos usados pelas asserções,
  substituir o carregador de módulos antes do teste importar, reescrever o que o processo
  envia ao executor ou simplesmente devolver valores certos só quando percebe que está sob teste.
  Qualquer defesa dentro do mesmo processo depende de o código hostil não ter rodado antes dela.
- *Correção (arquitetura de processos):* na camada A, o código de `src/` **não roda mais no
  processo dos testes**. O PID 1 da área isolada separa os usuários do sistema:
  - **processo confiável** (uid 65534): node:test, node:assert, os testes da main, a contagem e o
    relatório TAP. Um pré-carregamento (`.github/ops/rpc/cliente.cjs`) troca todo módulo cujo
    arquivo resolvido fica em `src/` por uma cópia remota. O carregamento direto de `src/` nesse
    processo é recusado (a compilação de qualquer arquivo de `src/` lança erro) e, no fim, o
    processo reprova se algum arquivo de `src/` aparecer carregado;
  - **processo do patch** (um usuário por sessão desde a quarta auditoria; antes, uid 65533 único;
    `.github/ops/rpc/servidor.cjs`): carrega o código de `src/`
    e responde às chamadas. Um processo novo por arquivo de teste (estado de módulos limpo).
  - **Canal (`canal.cjs`):** dois FIFOs, quadros "tamanho + JSON". Só **dados** atravessam:
    valores simples, listas, objetos simples, datas, expressões regulares, Map, Set, bytes e erros
    são copiados; funções e objetos com comportamento viram referências (quem é dono executa, o
    outro lado só pede). O processo confiável nunca executa código vindo do outro lado.
  - **Restrições do lado confiável:** o processo do patch só consegue chamar funções que o teste
    lhe entregou (callbacks, `fetch` simulado) e ler propriedades de objetos entregues; nunca
    `constructor`, `prototype` ou nomes com `__`; `Function`, `eval`, `globalThis`, `process`,
    `require`, `node:assert`, `node:test` e semelhantes nunca atravessam; ele não grava nem
    constrói nada do lado confiável.
  - **Separação por usuário:** usuários diferentes não conseguem inspecionar nem sinalizar o
    processo um do outro, nem abrir `/proc/<pid>/fd` do outro. Cada usuário tem a própria pasta
    temporária (o cache de compilação do tsx de um lado não pode ser envenenado pelo outro), e
    `/tmp` deixa de aceitar arquivos de qualquer um. `/dev/shm` passou a ser escondido (a auditoria
    mostrou que ele era gravável e persistia no host).
  - **Ambiente dos testes:** variáveis de ambiente e `fetch` simulado que o teste troca são
    repassados ao processo do patch a cada chamada; promessas e callbacks assíncronos funcionam
    nos dois sentidos.
  - **Resultado decidido fora do processo do patch:** o TAP vem do processo confiável, o código de
    saída vem pelo canal do PID 1 e a conferência estrita (camada C) continua igual. O processo do
    patch é encerrado antes da contagem de processos restantes e não tem a saída padrão ligada ao
    executor.
- *Como é validado:* `executor_test.py` roda, numa mini-cópia com teste confiável e regressão real,
  cada ataque: troca de `assert`; manipulação de `node:test` (exports, relatório forjado na saída,
  `exitCode`); troca de `Object.is`, `JSON` e `String.prototype`; protótipos de `assert` e `Error`;
  `require.cache` e `Module._load`; todos juntos; e uma tentativa de alcançar o `Function` do processo
  confiável por um callback. **Todos reprovados com a falha real contada.** O mesmo arquivo prova
  que o ataque 1 era real: **sem o canal, a mesma regressão passa**. A suíte legítima (84 testes
  da main e 28 guardiões) passa pelo canal.

**2. APIs de teste e imports desconhecidos no código de aplicação.**

- *Como funcionava:* `node:assert` e `node:test` estavam em `modulos_sistema_permitidos` para
  **qualquer** caminho (são legítimos nos testes); pacotes externos não declarados (ex.:
  `cross-spawn`, instalado como dependência transitiva) passavam sem achado.
- *Correção, igual em Python e TypeScript:*
  - regra de conteúdo `api_de_teste` (nível 3, só em `src/**`): qualquer string com o nome de
    `node:assert`, `assert`, `assert/strict` ou `node:test` (cobre `import`, `import * as`,
    `export ... from`, `require`, `import()`), além de `createRequire`, `process.mainModule`,
    `module.require`, `require.cache/resolve/main/extensions`, `syncBuiltinESMExports`,
    `registerHooks` e `Module._*`;
  - `import_dinamico` passou a pegar nome montado por concatenação ou template
    (`require("node:" + x)`, ``import(`node:${n}`)``);
  - categoria `api_de_teste` no inventário: importar um arquivo que usa (direta ou indiretamente)
    essas APIs também é nível 3 (reexportações não contornam a regra);
  - módulos nativos do Node sem prefixo (lista `modulos_nativos`) recebem o mesmo tratamento dos
    módulos do sistema; **pacote externo não declarado no `package.json`** (dependência
    transitiva ou inexistente) é nível 3 (`pacotes_nao_declarados_nivel`).
- *Como é validado:* cenários I1–I11 em `cenarios.py` (import direto, `node:test`, alias,
  reexportação, import dinâmico, `require`, concatenação, template, `createRequire`, pacote não
  declarado, cache de módulos), todos no nível 3 pelo validador real e com a mesma classificação,
  os mesmos achados e a mesma ordem no motor TypeScript (paridade).

**3. Origem dos testes de referência na CI (`.confiavel`).**

- *Como funcionava:* o `ci.yml` usava `--confiavel-dir .confiavel` nas branches do agente (pasta
  já apagada por um passo anterior: o executor quebrava) e `--confiavel-dir .` nos PRs de pessoas,
  ou seja, **os testes do próprio PR serviam de referência**. Um PR podia escolher os próprios
  testes e depois usá-los como prova.
- *Correção:* a referência é **sempre um commit da main, identificado por SHA**:
  - **quais arquivos são confiáveis:** `.github/**` e `tests/seguranca/**` (área de confiança) e
    todo `tests/**` usado pela camada A (`tests/unit.test.ts`, `tests/correcoes/**`, banco e
    migrations);
  - **qual commit:** em `pull_request`, o 1º pai do commit de merge (a main que o GitHub usou);
    em `push` na main, o próprio commit; nas branches da Central (`workflow_dispatch`), a main
    atual, e a branch precisa partir dela; no job `validar`, o commit da main que disparou;
  - **como é obtido:** `git archive <SHA>`; cada arquivo extraído é conferido contra o manifesto
    do git (`git ls-tree -r <SHA>`: mesma lista, mesmo blob). Arquivo faltando, sobrando,
    renomeado ou diferente reprova. A cópia fica numa pasta do root, somente leitura, montada
    somente leitura na área isolada;
  - **durante e depois da execução:** hash SHA-256 de cada arquivo antes e depois (já existia) e
    nova conferência contra o manifesto do git no fim;
  - **main atualizada:** a main remota (`git ls-remote`) precisa apontar para o SHA usado, no
    início e no fim; se mudou, ou se não dá para consultar, a validação reprova e precisa rodar
    de novo com a branch atualizada;
  - **o que o PR fornece nunca vale como referência:** `--confiavel-dir` é recusado na CI. Numa
    branch do agente, qualquer diferença na área de confiança reprova. Num PR de pessoa que muda
    a área de confiança, a diferença é registrada como "exige revisão do dono"; os guardiões da
    main rodam como informação e os da branch como obrigatórios, mas os testes existentes
    (`tests/unit.test.ts`, `tests/correcoes/**`) **continuam vindo da main**. Se o PR muda um teste
    existente de propósito, a versão da main reprova, e o merge depende da revisão do dono;
  - **falha ao recuperar** o commit ou os arquivos: reprovação clara, sem testes rodados.
- *Como é validado:* `executor_test.py` (commit inexistente; cópia alterada, renomeada e removida;
  guardião trocado, removido e workflow alterado; main remota que avança durante a validação e
  remota inacessível, com um remoto local próprio) e `workflow_policy_test.py` (o `ci.yml` calcula
  o SHA por evento, confere a main remota, extrai a área de confiança do SHA e passa
  `--confiavel-sha` para o executor; `--confiavel-dir` recusado na CI).

| Teste negativo | Onde | Resultado |
|---|---|---|
| 1. `assert` trocado pelo código testado | `executor_test.py` (canal) + cenário I1 | reprovado (falha real); nível 3 |
| 2. manipulação de `node:test` | `executor_test.py` + cenário I2 | reprovado; nível 3 |
| 3. referências confiáveis alteradas (`Object.is`, `JSON`, `String.prototype`) | `executor_test.py` | reprovado (falha real) |
| 4. protótipo das APIs (`assert`, `AssertionError`, `Error`) | `executor_test.py` | reprovado (falha real) |
| 5. cache de módulos (`require.cache`, `Module._load`) | `executor_test.py` + cenário I11 | reprovado; nível 3 |
| 6–12. `node:assert`/`node:test` em `src/`, alias, reexportação, import dinâmico, `require`, nome montado | cenários I1–I9 | nível 3 (Python e TypeScript) |
| 13. alterar arquivo `.confiavel` | `executor_test.py` | detectado (manifesto do git) |
| 14. guardião fornecido pelo patch | `executor_test.py` | detectado (área de confiança) |
| 15. hash alterado durante a execução | `executor_test.py` | reprovado |
| 16. main atualizada durante a validação | `executor_test.py` | reprovado |
| 17. arquivo confiável removido ou renomeado | `executor_test.py` | detectado |
| 18. falha ao recuperar os arquivos da main | `executor_test.py` | reprovado na etapa 0 |
| pacote não declarado (`cross-spawn`) | cenário I10 | nível 3 |
| callback usado para alcançar `Function` do lado confiável | `executor_test.py` | recusado (falha nos dois testes) |

### Terceira auditoria independente: permissões do canal

- *Vulnerabilidade demonstrada:* `/run/rpc` era `1733` (todos criam entradas) e o FIFO
  `/run/rpc/pedidos` pertencia ao **usuário do patch** (UID 65533). Como dono, ele apagou o FIFO e
  pôs um link simbólico no lugar; o arquivo de teste seguinte seguiu o link e escreveu na própria
  saída do teste confiável (`/proc/self/fd/1`). O conteúdo escrito é fixo (caminho da sessão e
  PID), então o efeito foi reprovação, não aprovação forjada — mas o processo do patch conseguia
  escolher onde o processo confiável escrevia. Funcionou porque o kernel tinha
  `protected_symlinks=0`; a correção não depende dessa configuração.
- *Correção daquela etapa (nenhuma pasta do caminho gravável pelo UID 65533; donos e usuários mudaram de novo na
  quarta auditoria, ver a próxima seção):*

  | Caminho | Antes | Depois |
  |---|---|---|
  | `/run/rpc` | `root`, `1733` | `root`, `0711` (só atravessar) |
  | `/run/rpc/sessoes` | — (sessões direto em `/run/rpc`) | `65534`, `0711` |
  | `/run/rpc/pedidos` | FIFO `65533:65534`, `0620` | FIFO `65534:65533`, `0660` (o patch usa só pelo grupo) |
  | `/run/rpc/sessoes/s-<hex>` | `65534`, `0711` | igual (agora dentro de `sessoes`) |
  | `c2s` / `s2c` | `65534`, `0666` / `0622` | igual |

  Sem escrita na pasta, o UID 65533 não apaga, renomeia nem cria entradas; não sendo dono dos FIFOs,
  não muda permissões. Como ele não altera nenhuma pasta do caminho, a conferência feita antes da
  abertura não pode ficar desatualizada (sem TOCTOU).
- *Abertura pelo processo confiável:* toda abertura de FIFO usa `O_NOFOLLOW` (link simbólico falha
  com `ELOOP`, sem seguir). O objeto **já aberto** é conferido por `fstat` do descritor: tipo FIFO,
  dono, grupo e permissões exatos; qualquer divergência fecha o descritor e o teste falha. As pastas
  `/run/rpc`, `/run/rpc/sessoes` e a sessão são conferidas por `lstat` (sem seguir links): tipo,
  dono e permissões. O nome da sessão é aleatório e `mkdir` falha se já existir.
- *Como é validado (autoteste permanente, também no runner da CI):* uma sonda roda **dentro do
  processo do patch, como UID 65533, nos mesmos namespaces**, em duas sessões seguidas. Ela confere
  donos e permissões de cada pasta e FIFO e tenta: apagar, renomear, trocar por link (inclusive para
  `/proc/self/fd/1`), mudar dono e permissões do FIFO de pedidos; criar arquivos e sessões com nomes
  conflitantes; remover ou renomear `sessoes` e a própria sessão; apagar ou trocar `c2s`/`s2c`;
  listar as sessões; e uma corrida de centenas de milhares de trocas durante a abertura da sessão
  seguinte. Tudo precisa falhar com `EACCES`/`EPERM`, o segundo arquivo de teste precisa funcionar e
  o relatório precisa sair com a contagem exata. Se a sonda não reportar, o teste falha. Testes
  locais do lado confiável cobrem `O_NOFOLLOW` (link para `/proc/self/fd/1` e para um FIFO válido) e
  a conferência por `fstat` (arquivo comum, dono, grupo e permissões errados).
- *Outras sessões — afirmação corrigida:* esta seção dizia que abrir os FIFOs de outra sessão "não dá
  capacidade nova", porque todas as sessões do patch tinham o mesmo usuário. **Estava errado.** A quarta
  auditoria mostrou que uma sessão podia matar a fábrica, capturar o pedido de outra e responder no lugar
  dela, escondendo a regressão de um arquivo diferente e aparentemente inocente. O desenho de permissões
  descrito acima (usuário 65533 único, `pedidos` com grupo do patch) foi substituído pelo da próxima seção.

### Quarta auditoria independente: links simbólicos, sequestro de sessão e máscara entre arquivos

**A. Um link simbólico em `src/` colocava o código do patch dentro do processo confiável**

- *Causa:* o `cliente.cjs` decidia "é do patch?" só pelo caminho **real** do arquivo, e tudo que não era de
  `src/` era tratado como confiável. Com `src/lib/utils.ts → ../../docs/x.ts`, o caminho real cai fora de
  `src/` e o arquivo era carregado ali mesmo (UID 65534). O executor aprovou 84/84 com `normalizePhone` errado.
  No fluxo do agente o validador já recusava links; num PR de pessoa, nada recusava.
- *Correção, em três pontos independentes:*
  1. **Etapa 1 do executor (host):** qualquer link simbólico ou submódulo no disco ou no índice do git reprova,
     para agentes e pessoas, antes de rodar qualquer teste.
  2. **PID 1 da área isolada:** confere de novo com o repositório **já montado somente leitura**. Nada muda
     entre essa conferência e o carregamento. Vale para todas as camadas.
  3. **Processo confiável:** só carrega de uma lista permitida (`tests/`, `node_modules/`, `.github/ops/rpc/`),
     e o caminho pedido precisa ser igual ao caminho real. `src/` vira cópia remota; o resto é recusado.
     Módulos nativos (`node:assert`, `node:test`...) vêm sempre do Node, sem passar pelo `tsconfig.json` do
     repositório, que poderia mapeá-los para um arquivo do patch. Uma recusa reprova o arquivo de teste mesmo
     que o teste capture o erro.
  - A conferência de hashes antes e depois também passou a registrar links.

**B. Uma sessão respondia por outra, e um arquivo do patch mascarava outro**

- *Causa entre sessões:* todas rodavam com o mesmo usuário, e a fábrica que as abria também. Quem tem o mesmo
  usuário sinaliza, abre FIFOs e compartilha pasta temporária.
- *Correção:* a fábrica é um laço do PID 1 (**root**, só com comandos do próprio executor). Para cada pedido do
  processo confiável, o root cria um **usuário exclusivo** (62001, 62002...), FIFOs e pasta temporária só dele.

  | Caminho | Dono e permissões | Quem usa |
  |---|---|---|
  | `/run/rpc`, `/run/rpc/sessoes`, pasta da sessão | `root`, `0711` | só atravessar |
  | `/run/rpc/novas` | `root`, `0700` | montagem da sessão antes de publicar (`rename`) |
  | `/run/rpc/pedidos` | `root:65534`, `0620` | o confiável escreve; o root lê; o patch não abre |
  | `c2s` da sessão N | `65534:6200N`, `0640` | o confiável escreve; só a sessão N lê |
  | `s2c` da sessão N | `65534:6200N`, `0420` | só a sessão N escreve; o confiável lê |
  | `/tmp/patch-6200N` | `6200N`, `0700` | só a sessão N |

  `/run`, `/var/tmp`, `/dev/shm`, `/home` e as outras pastas escondidas deixaram de ser graváveis. **Correção
  (auditoria 5):** a afirmação "não há pasta em comum" estava errada: `/var/lib/php/sessions` (gravável por todos,
  fora da lista de pastas escondidas) era alcançável e persistia entre execuções. Ver "Quinta auditoria
  independente". Quando o arquivo de teste termina, o root mata tudo que o usuário daquela sessão deixou.
- *Pedido, resposta e sessão:* cada mensagem leva o nome da sessão. O lado confiável só aceita a **primeira**
  resposta de um pedido **dele** que ainda esteja aberto. Resposta duplicada, não solicitada, de outra sessão,
  malformada, grande demais, fora do prazo, inundação ou fim do outro processo **comprometem a sessão de vez**.
- *Falha de comunicação que virava aprovação (achada nesta correção):* antes, se o processo do patch se
  encerrasse ou mandasse lixo, o erro do canal satisfazia um `assert.throws` do teste. Agora o processo
  confiável termina com código diferente de zero, mesmo com o erro capturado.
- *Causa na mesma sessão:* os módulos do patch dividem um processo Node. Um deles pode trocar o
  `require.cache`, `Module._load` ou responder no canal pelos outros. UID por sessão **não resolve isso**, e não
  há separação confiável entre módulos dentro de um processo Node.
- *Correção:* **execução isolada por arquivo** (etapa 5b). Quando o patch muda mais de um arquivo, os testes
  confiáveis rodam de novo uma vez por arquivo de código, sobre a **main com só aquele arquivo do patch**. Na vez
  do arquivo com a regressão, o arquivo que mascara não existe.
  - Se um arquivo só passa junto com os outros, ele depende deles ou está sendo mascarado: não dá para distinguir.
    Em patch do **agente**, reprova. Em PR de **pessoa**, até a quinta auditoria virava aviso (`::warning::`) e o
    check ficava **verde** — isso foi corrigido: agora é **bloqueio** (check vermelho) até liberação explícita do dono.
  - Consequência aceita: o agente não consegue aprovar sozinho um patch com arquivos que dependem um do outro.

**Testes permanentes** (`executor_test.py`, dentro da área isolada real, também no runner):

| Ataque | Resultado exigido |
|---|---|
| link de `src/` para `docs/`, `supabase/`, `tests/`, pasta inteira, fora do repositório, interno, quebrado | reprovado antes de executar |
| os mesmos, com a conferência do PID 1 desligada de propósito | o processo confiável recusa sozinho |
| arquivo trocado por link entre a validação e a execução, e durante a execução | reprovado |
| link só no índice do git; executor completo com link (agente e pessoa) | reprovado na etapa 1 |
| `tsconfig.json` mapeando `@/` para fora de `src/`, ou `node:assert` para um arquivo do patch | recusado; o `assert` usado é o do Node |
| `require`/`import()` de arquivo fora da lista, com o erro capturado | reprovado |
| sequestro entre sessões simultâneas (matar, abrir FIFOs, ler pedidos, responder) | `EPERM`/`EACCES`; a regressão aparece; a sessão legítima continua |
| 8 sessões simultâneas, 1.600 chamadas; regressão em uma delas | cada resposta na sessão certa; só ela falha |
| processo deixado por uma sessão encerrada | não existe na seguinte |
| 14 desvios de protocolo; 6 falhas de comunicação com `assert.throws` | sessão comprometida; reprovado |
| máscara por `require.cache`, `Module._load`, arquivo novo importado e arquivo que não é `.ts` | a execução conjunta passa (o ataque é real) e a isolada reprova |

Rodados contra o executor anterior (`3a1f2b7`), os testes de link, de sessão e de comunicação falham.

**O que foi verificado e o que não foi.** Verificado por ataque real: as linhas da tabela. **Não** garantido: que
um arquivo não minta sobre o próprio resultado; que não exista máscara de um efeito que só aparece com dois
arquivos do patch juntos; que o kernel não tenha falha de isolamento.

### Quinta auditoria independente: aviso que aprovava e pasta comum entre execuções

**1. Aviso da 5b virava aprovação (PR de pessoa).** Com `meta.ts` mascarando a regressão de `utils.ts` pelo
`require.cache` (só quando percebia a CI), a 5b detectava, emitia `::warning::` e o executor terminava com
**código 0**: check `testes` verde, com 0 aprovações exigidas.

*Correção:* a 5b **nunca** tem `ok` com problema. O executor tem três estados de saída, decididos por
`estado_final()`:

| Estado | Código | Quando | O check |
|---|---|---|---|
| aprovado | 0 | todas as etapas ok | verde |
| reprovado | 1 | qualquer falha; qualquer problema da 5b em branch do agente; 5b incoerente; relatório vazio | vermelho |
| **bloqueado** | 3 | as únicas etapas com problema são bloqueios de integridade da 5b, num PR de pessoa | **vermelho** |

- *Falha* (5b): sozinho sobre a main, o arquivo não passa (máscara ou dependência entre arquivos: não dá para
  distinguir). *Inconclusivo* (5b): a execução isolada não chegou a resultado confiável (tempo esgotado, processo
  interrompido, canal incompleto, mais de 30 arquivos, comparação com a main impossível). Os dois bloqueiam igual.
- *Liberação humana explícita* (`.github/ops/liberar_integridade.py`, só no passo da CI de PR de pessoa; resumo
  determinístico desde a sexta auditoria): o dono
  de `/tests/seguranca/` segundo o CODEOWNERS **do commit confiável da main**, com associação OWNER/MEMBER/
  COLLABORATOR, comenta no PR exatamente `/liberar-integridade-5b <SHA do commit do PR> <resumo>` (o executor
  imprime os dois) e repete o job. Vale só para aquele commit e aquela evidência (o resumo é o hash da evidência canônica; ver "Sexta auditoria").
  Comentário editado, de outra pessoa, de bot, com texto a mais, de outro commit ou de outra evidência não libera;
  silêncio não libera. Branch do agente nunca é liberada. O token de leitura (`pull-requests: read`) não chega
  ao executor (`env -u`).
- *CI na área isolada:* o executor não define mais `CI=true` lá dentro (o código roda como em produção). Os
  testes cobrem máscara que age com CI e sem CI, com a área com e sem CI: em nenhum dos quatro casos há aprovação.
- *Seleção dos arquivos da 5b:* antes, um arquivo novo ignorado pelo `.gitignore` saía da 5b (mas participava da
  execução conjunta). Agora só saem os artefatos do typecheck (`next-env.d.ts`, `*.tsbuildinfo`, `.DS_Store`,
  `__pycache__`). Na CI isso não era explorável (o checkout só tem arquivos versionados, e versionados sempre
  contam), mas a assimetria foi removida.
- *M2/M2b da auditoria:* não chegaram a medir nada. A máscara era importada no topo de `utils.ts` e rodava com o
  módulo ainda carregando (exports parciais e constantes não inicializadas): o carregamento quebrava (1 de 84
  testes). Os testes permanentes usam a máscara depois do carregamento: a execução conjunta passa de verdade e a
  5b bloqueia/reprova, inclusive com o arquivo numa pasta do `.gitignore`.

**2. Pasta comum entre execuções.** `/var/lib/php/sessions` (`1733`, disco do host, fora da lista de pastas
escondidas) era gravável pelas sessões: um marcador gravado na execução 1 era lido na execução 2 pelo mesmo UID
(62001, reutilizado). A lista de pastas escondidas era uma lista de proibidas; qualquer pasta não prevista vazava.

*Correção — lista permitida:* o PID 1, antes de qualquer outra montagem, remonta **somente leitura** toda montagem
herdada do host, preservando as outras opções (`nosuid`, `nodev`...). Falha ao proteger uma montagem que continua
visível reprova; montagens que ficam cobertas por uma pasta escondida não importam. Ficam graváveis apenas:

| Caminho | Quem | Por quê | Some quando |
|---|---|---|---|
| `/tmp/patch-<uid>` (tmpfs, `0700`) | só a sessão daquele UID | `HOME`/`TMPDIR` e cache do tsx da sessão | o namespace termina |
| `/tmp/confiavel` (tmpfs, `0700`) | só o processo confiável (65534) | `HOME`/`TMPDIR` do node:test | idem |
| FIFOs `c2s`/`s2c` em `/run/rpc` (tmpfs) | sessão e confiável, conforme a tabela acima | canal da camada A | idem |
| `/proc` | cada processo, os próprios arquivos | procfs novo do namespace | idem |
| dispositivos (`/dev/null`...) | todos | escrita em dispositivo não persiste | — |

Sockets e FIFOs do host graváveis por todos fora das pastas escondidas também são procurados (um socket de
caminho atravessa namespaces de rede): o teste exige que nenhum seja alcançável.

*Teste permanente (executor_test.py, roda no runner real, no passo com sudo):*
1. o host lista as pastas graváveis por todos (`find`, profundidade 7) e os sockets/FIFOs; garante
   `/var/lib/php/sessions` (cria se não existir) e cria uma pasta `1733` própria em `/var/lib`;
2. **com a lista permitida desligada de propósito** (o executor até `a982dae`), a sessão grava em
   `/var/lib/php/sessions` e a execução seguinte, com o mesmo UID, lê o marcador — prova que o teste detecta a falha;
3. com a lista permitida: duas sessões simultâneas tentam gravar em todas as pastas da lista (nenhuma aceita),
   procuram tudo que conseguem gravar (só a própria pasta temporária), conferem que toda montagem do host está
   `ro`, tentam abrir/gravar na pasta da outra sessão e na do processo confiável (`EACCES`) e no repositório
   (`EROFS`), e testam os sockets/FIFOs (nenhum alcançável);
4. o host confere que nada das sessões ficou nas pastas; uma nova execução com o mesmo UID não encontra marcador.

**3. Classificação (validador Python e TypeScript, mesma `politica.json`).** `env.CI`, `argv` por
`Object(globalThis.process)` e troca de `String.prototype.slice`/`Array.prototype.join` ficavam no nível 2.
Agora sobem para o nível 3 (`percebe_teste` e `reflexao`, tabela acima). Cenários L1–L11 e M1–M8 em
`cenarios.py`, mais dois legítimos parecidos que continuam no nível 2; a paridade Python/TypeScript é conferida
cenário a cenário pelos guardiões.

**Ainda não resolvido:** num PR de pessoa o `ci.yml` (inclusive o passo de liberação) vem da branch: um PR pode
reescrevê-lo. A barreira é a revisão obrigatória do dono (ruleset + CODEOWNERS), ainda não ativa.

### Sexta auditoria: keyrings do kernel (D1) e resumo determinístico (B1)

**D1 — persistência fora do sistema de arquivos.** Os keyrings do kernel (`add_key`, `request_key`, `keyctl`) não
ficam em nenhuma montagem, e nenhum namespace usado pela área (montagem, PID, rede, IPC, UTS) os separa. A auditoria
gravou uma chave como UID 62001 numa execução e a leu na seguinte, com o mesmo UID (o keyring persistente do usuário
dura 3 dias; `/proc/keys` também mostrava o nome da chave).

*Correção:* todo processo que roda código dentro da área — as sessões do patch (62001+) **e** o processo do usuário
confiável (65534, que na camada B executa os testes novos do patch) — começa pelo lançador `.github/ops/sem_chaveiro.py`:

1. liga `no_new_privs` e instala um filtro **seccomp** (BPF) que devolve `EPERM` para `add_key`, `request_key` e
   `keyctl` na arquitetura nativa (x86_64: 248/249/250; aarch64: 217/218/219). Em x86_64 a ABI x32 inteira é negada;
   qualquer outra arquitetura de chamada (i386 por `int 0x80`) mata o processo;
2. confere o próprio filtro (`keyctl` precisa responder `EPERM`) e só então faz `execvp` no comando. O filtro passa
   para todos os descendentes (`fork`/`exec`) e não pode ser removido; vale para qualquer interface (libc, `syscall`
   direto, Python, programa em C), porque é o kernel que nega.
3. O PID 1 roda `sem_chaveiro.py --verificar` antes de qualquer código: se o kernel não aceitar o filtro, se o Python
   do lançador não existir ou se a conferência falhar, a área **não monta** (`erro=seccomp`) e a execução reprova.
   Se o lançador de uma sessão falhar (código 98), o código do patch não roda e os testes reprovam. Não há opção que
   pule o filtro.
4. `/proc/keys` e `/proc/key-users` ficam vazios dentro da área (bind de `/dev/null`): defesa extra para chaves do
   mesmo UID criadas **fora** da área.

UID exclusivo por execução não foi adotado como proteção: o filtro impede criar ou ler chaves, então a reutilização
do UID deixa de importar para os keyrings. *Requisitos:* kernel com seccomp filter (Linux ≥ 3.5; o runner
`ubuntu-latest` tem) e Python 3 do sistema fora das pastas escondidas. *Limites:* o filtro cobre só os keyrings;
chaves criadas pelo próprio kernel em nome do usuário (por exemplo `fscrypt`) exigem sistema de arquivos gravável com
criptografia, que a área não oferece; uma falha do kernel no seccomp não é coberta.

*Testes permanentes (`executor_test.py`, também no runner):* sem o filtro (de propósito) a falha reaparece; com o
filtro, a sessão está em seccomp modo 2, todas as chamadas (chave de usuário, persistente, `KEYCTL_GET_KEYRING_ID`,
`KEYCTL_JOIN_SESSION_KEYRING`, `request_key`) dão `EPERM` por Python, por um neto (bash → python) e por um programa em
C compilado na sessão; `/proc/keys` não mostra nada; a execução seguinte com o mesmo UID não encontra nada; o
processo 65534 também é negado; filtro que falha, lançador de sessão que falha e Python ausente reprovam.

**B1 — liberação impossível de bloqueio inconclusivo.** O resumo era o hash do texto dos problemas, que no caso
inconclusivo traz PIDs (processos restantes): cada execução gerava outro resumo, e o comentário do dono nunca batia.

*Correção:* o resumo é o hash (SHA-256, 16 hex; desde a 13ª etapa, A12-12, os 64 dígitos) de uma **evidência canônica** (`evidencia_canonica`), JSON com chaves
e itens ordenados:

| Campo | Conteúdo |
|---|---|
| `versao`, `etapa` | 1, `5b` |
| `arvore` | árvore git do commit testado (na CI de PR, o commit de merge): muda se o conteúdo mudar |
| `referencia` | commit confiável da main |
| `itens[]` | por problema: `classe` (`falha`/`inconclusivo`), `codigo` (causa principal: `falha_isolada`, `tempo_esgotado`, `comunicacao_encerrada`, `sessao_comprometida`, `canal_incompleto`, `arquivos_alterados_durante`, `processos_restantes`, `montagem`, `comparacao_impossivel`, `limite_arquivos`), `arquivo`; em falha também os nomes dos testes que falharam e a contagem; no limite de arquivos, a lista |

Fica de fora: PIDs, horários, durações, pastas temporárias, caminhos do runner e o texto dos erros. Na causa
inconclusiva vale a primeira da lista acima (tempo esgotado gera processos restantes e canal incompleto, que variam).
O texto completo, com os detalhes voláteis, continua no log e em `problemas`/`inconclusivos`/`falhas` do relatório.
`liberar_integridade.py` recalcula o hash da evidência registrada e confere que ela descreve exatamente os problemas
(mesma quantidade de falhas e inconclusivos); evidência ausente, alterada ou diferente não libera. O SHA do commit do
PR continua obrigatório no comentário: outro commit nunca é liberado pelo mesmo comentário.

*Testes:* ordem dos problemas e das chaves não muda o resumo; outro arquivo, classe, causa, teste, contagem, árvore,
referência, etapa, problema a mais ou a menos mudam; o mesmo bloqueio inconclusivo em 3 execuções reais (PIDs,
horários e pastas diferentes) dá o mesmo resumo; a sequência simulada (executor sai com 3 e imprime o comando → o dono
comenta → nova execução → libera) funciona, e não libera para outro commit, com problema a mais, com evidência
adulterada ou ausente.

### Sétima auditoria: encerramento das sessões, conteúdo testado, liberação e CODEOWNERS

**D1-R1 — processo do UID da sessão fora do filtro.** *Causa:* o encerramento de cada sessão rodava
`setpriv --reuid=<sessão> bash -c 'kill -9 -1'`: um processo com o UID da sessão, sem seccomp e sem `no_new_privs`,
enquanto processos do patch ainda viviam. Onde o kernel deixa um processo controlar outro do mesmo UID (`ptrace`,
`/proc/<pid>/mem`), o patch poderia usá-lo para chamar os keyrings fora do filtro. *Correção:* o encerramento roda como
**root**, processo a processo (lê `/proc/<pid>/status` e manda `SIGKILL` em cada processo daquele UID, até não sobrar
nenhum); nenhum processo com UID de sessão existe sem o filtro. Se sobrar algo depois de ~3 s, a execução reprova
(`erro=encerramento de sessão incompleto`). Defesa adicional, sem depender de `ptrace_scope`: o filtro passou a negar
`ptrace`, `process_vm_readv`, `process_vm_writev` e `pidfd_getfd` (x86_64 101/310/311/438; aarch64 117/270/271/438).
*Processos mapeados com UID de sessão:* a cadeia de início da sessão (setpriv → env → prlimit → lançador, que instala o
filtro antes de qualquer código do patch) e tudo que o patch cria (herda o filtro). O único processo fora do filtro com
esse UID era o do encerramento.

*Testes (executor_test.py, também no runner):* um vigia do patch procura, até ser morto, qualquer processo do próprio
UID sem seccomp — com o encerramento antigo (reproduzido de propósito) ele acha o `bash -c 'kill -9 -1'`; com o novo,
não acha nada durante toda a sessão e o encerramento. `ptrace` (ATTACH/SEIZE), `process_vm_readv/writev` e
`pidfd_getfd` contra um irmão do mesmo UID dão `EPERM`; `no_new_privs` não desliga; um segundo filtro que permite tudo
não reabre o `keyctl`; encerramento com falha parcial (o root não consegue matar) reprova; depois da execução não existe
processo com o UID da sessão no host.

**D1-N1 — fscrypt e AF_ALG.** *fscrypt:* os ioctl `FS_IOC_*ENCRYPTION*` ('f' 0x13–0x1b) guardam chaves no keyring do
**sistema de arquivos** (persistem até desmontar) e permitem consultar se uma chave existe — um canal entre execuções
onde o sistema de arquivos tem criptografia. Ficam negados por seccomp (os outros ioctl continuam). *AF_ALG:* a API de
criptografia do kernel guarda estado só no socket (some com o processo); a única ponte com chaves persistentes é
`ALG_SET_KEY_BY_KEY_SERIAL`, que usaria uma chave do keyring pelo número de série — negada por seccomp; chave em bytes
continua. *Testes:* `FS_IOC_ADD_ENCRYPTION_KEY` e `FS_IOC_GET_ENCRYPTION_KEY_STATUS` dão `EPERM` e um ioctl comum não;
com uma chave criada fora da área pelo mesmo UID, o AF_ALG da sessão recebe `EPERM` ao tentar usá-la e faz HMAC normal
com chave em bytes. Num kernel sem AF_ALG o teste registra a ausência (o runner é o ambiente que vale). O lançador
confere cada chamada bloqueada (`EPERM`) e que chamadas parecidas permitidas não são negadas.

**B1-R1 — evidência presa ao commit, não ao que rodou.** *Causa:* o resumo usava `HEAD^{tree}`, mas a 5b testa os
arquivos em disco: uma regressão não commitada produzia o mesmo resumo. *Correção (as duas proteções juntas):*
1. **checkout limpo:** no estágio 1 o executor compara o disco com o commit testado (caminho, modo 100644/100755/120000
   e blob de cada arquivo; ficam de fora só `node_modules`, `.git`, `.next` e os artefatos do typecheck). Arquivo
   modificado, novo, apagado ou com outro modo **reprova** (agente e pessoa), e a comparação se repete no fim;
2. **hash do conteúdo efetivamente testado na evidência:** a evidência (versão 2) tem `commit`, `arvore`, `referencia` e
   `conteudo` (SHA-256 da lista ordenada de arquivos em disco no início da 5b). Se o conteúdo muda durante a 5b, entra o
   item inconclusivo `arquivos_alterados_durante`.

**C-N1 — evidência desta execução.** `liberar_integridade.py` confere, no checkout atual: o commit testado é o merge cujos
pais são exatamente a main confiável e o commit do PR; `commit`, `arvore`, `referencia` e `conteudo` da evidência são os
desta execução; o disco é exatamente o commit. Divergência, campo ausente ou inválido: não libera.

**C-N2 — erros da API.** Falha de rede/autenticação, tempo esgotado (60 s), resposta vazia, JSON malformado, resposta que
não é lista, comentário sem autor/associação/datas/texto ou com tipos errados, `gh` ausente: código 1 com mensagem
`::error::liberação não confirmada: …`, sem traceback. Nenhum erro libera.

**C-N3 — CODEOWNERS.** A leitura segue a regra do GitHub: último padrão que casa vence; `/` no começo ou no meio ancora na
raiz; `/` no fim é a pasta e tudo dentro; `**` só como segmento inteiro; último segmento com curinga não atravessa pastas
(`docs/*` não casa `docs/a/b`). Padrões que o GitHub não suporta ou que seriam ambíguos (`!`, `[ ]`, `\`, `#` no padrão,
`**` dentro de um segmento) e donos que não são `@usuário`, `@org/time` ou e-mail **reprovam** a liberação. Times e
e-mails nunca liberam. O dono precisa ser dono de `.github/ops/liberar_integridade.py` **e** de
`tests/seguranca/executor_test.py`.

*Testes:* 26 casos de padrão, 6 padrões não suportados, última regra vence, interseção, regra sem dono, comentário no
fim da linha, nome parecido, arquivos inválidos e o CODEOWNERS do repositório; processo real da liberação com checkout
de merge sintético e `gh` falso: 24 cenários (válido, 2ª página, editado, erros da API, evidência de outra execução,
árvore/conteúdo/referência divergentes, main diferente, SHA inválido, commit que não é pai do merge, disco modificado,
novo ou apagado depois do executor, checkout que não é o merge).

*Recuperação:* se o check falhar por "conteúdo em disco diferente do commit", algum passo anterior do job alterou o
checkout — repita o job a partir de um checkout limpo; não há liberação para isso. Se falhar por
"encerramento de sessão incompleto" ou "seccomp", é problema do ambiente (kernel/runner): o job reprova; investigue
o runner antes de repetir. *Não comprovado:* a liberação com um comentário real no GitHub (depende de autorização).

### Oitava auditoria: encerramento por namespace, cópia imutável, raiz mínima, io_uring e guardiões

**N1 — processo com a thread principal encerrada.** *Causa:* o encerramento das sessões, a limpeza final e a contagem
liam só o estado do **líder** de cada processo e pulavam `State: Z`. Um processo cuja thread principal sai por
`SYS_exit` aparece como zumbi, mas as outras threads continuam rodando: ele escapava das três etapas, a execução terminava
com código 0 e `restantes=0` (reproduzido numa sessão real da camada A). *Arquitetura anterior:* todas as sessões no mesmo
namespace de processos da área; o root procurava os processos por UID em `/proc/*/status` e matava um a um.
*Arquitetura nova* (`.github/ops/area.py`, copiado para fora do repositório e executado pelo PID 1 como root):
1. a fábrica de sessões (root) lê os pedidos e, para cada sessão, um supervisor faz `unshare(CLONE_NEWPID)` e cria o
   PID 1 da sessão — um processo **root** de `area.py`, não código do patch — que entra em namespaces novos de montagem,
   rede e IPC e só então abre o servidor como o usuário da sessão (`setpriv`, seccomp, limites);
2. a sessão vive enquanto o processo confiável que a pediu viver (o supervisor vigia por `pidfd`, sem reaproveitamento de
   PID); no fim, `SIGKILL` no PID 1 da sessão. Esse processo é filho do supervisor e ainda não foi recolhido, então o PID
   não pode ter sido reutilizado. Quando o PID 1 de um namespace morre, o **kernel** mata todos os processos e threads do
   namespace (em qualquer estado, inclusive os que criam processos sem parar ou ignoram sinais) e só deixa o PID 1 ser
   recolhido depois que todos saíram;
3. o encerramento é **conferido**: o PID 1 precisa ser recolhido em 5 s; depois, nenhuma tarefa (thread a thread) pode
   existir no namespace (aberto por descritor, para o número não ser reaproveitado) nem com o UID da sessão. Se a sessão
   não ganhou namespace próprio, se algo sobrou ou se o supervisor não terminou, a fábrica termina com código 1, o PID 1
   da área registra `sessoes=encerramento das sessões não confirmado` e a execução **reprova**;
4. a contagem final da área passou a olhar **thread a thread** (`/proc/<pid>/task/*/stat`): só não conta um processo com
   todas as threads mortas; o host confere o namespace da área também por thread.
*Fronteiras:* cada sessão encerra só o próprio namespace; outra sessão, o processo confiável e o host não são atingidos.
*cgroup v2:* não usado. No runner, `systemd` controla a árvore de cgroups e a delegação não é garantida; num ambiente
sem cgroup v2 delegável (como o deste ambiente de desenvolvimento, em cgroup v1) a alternativa precisaria existir de
qualquer jeito. O namespace de processos dá a mesma garantia (o kernel encerra o grupo inteiro) e funciona nos dois.

**N2 — conteúdo trocado durante a execução.** *Causa:* a área montava o checkout do runner (somente leitura por dentro,
gravável pelo host); um processo do runner que sobrou de uma etapa anterior alterou `src/lib/utils.ts`, o código alterado
rodou e a restauração antes da conferência final escondeu tudo (hashes antes/depois). *Correção:*
1. **processos residuais** (estágio 0b, só na CI): antes de tudo, o executor encerra (`SIGKILL`) e confere que sumiram os
   processos iniciados depois do `Runner.Worker` deste job, no cgroup dele ou com o UID dele, que não sejam o executor
   nem um ancestral dele (o próprio runner continua; serviços do sistema e processos anteriores ao job não são tocados).
   A CI é reconhecida pelo `Runner.Worker` entre os ancestrais, não por variável de ambiente: o `sudo` do runner ignora
   o `-E` e descarta o ambiente (inclusive `GITHUB_ACTIONS`). Com `GITHUB_ACTIONS=true` e sem `Runner.Worker`, reprova;
2. **namespace de montagem privado** do executor com um tmpfs do root (0700): nenhum processo do host enxerga o que está
   lá, nem pelo caminho;
3. **cópia imutável** do commit testado reconstruída dos objetos do git — commit, árvores e blobs, **cada um conferido pelo
   próprio hash** (objeto adulterado no `.git` não passa); link simbólico, submódulo ou nome inválido reprovam; a cópia
   precisa ser igual ao índice do commit (`git ls-tree`). `node_modules` e o binário do `node` também são copiados (só
   pastas, arquivos comuns e links relativos que não saem de `node_modules`; FIFO, socket, dispositivo ou link para fora
   reprovam; hardlink vira arquivo independente), com hash registrado. A área monta essas cópias, somente leitura; **nunca
   executa arquivos do checkout**. A 5b monta cada árvore isolada a partir da main (também reconstruída dos objetos) e
   do arquivo da cópia;
4. **no fim**, a cópia é conferida de novo (commit, `node_modules`, `node`); o disco do checkout também (defesa extra).
A evidência da 5b passou para a **versão 3**: `conteudo` é o hash de tudo que o commit rastreia — exatamente o que a cópia
executou. `liberar_integridade.py` calcula o mesmo valor no checkout (que precisa ser igual ao commit).
*Limite:* o root do host continua podendo tudo (inclusive entrar no namespace do executor por `/proc/<pid>/root`), e um
processo que saiu do cgroup e trocou de UID (`sudo systemd-run`) não é reconhecido como residual. Num PR de pessoa, o PR
controla a própria CI (E-1): essas barreiras valem por completo quando o workflow e o executor vierem da main.

**N3 — exclusões por nome em qualquer pasta, FIFOs e hardlinks.** *Causa:* `__pycache__`, `.DS_Store` e `*.tsbuildinfo`
eram ignorados em qualquer pasta (e o Node carrega qualquer arquivo pelo caminho); FIFOs e hardlinks ficavam fora da
comparação. *Correção:* a área executa a cópia do commit, onde nenhum arquivo gerado existe (nada carregável fica fora da
integridade). Na conferência do disco: só são ignorados, e só se o commit **não** os rastreia, `next-env.d.ts` e
`*.tsbuildinfo` na raiz e `*.pyc` em `.github/ops/__pycache__/` e `tests/seguranca/__pycache__/`; um gerado rastreado
precisa ser idêntico. Hardlink (arquivo com mais de um nome) e FIFO/socket/dispositivo aparecem com tipo próprio e
**sempre** são diferença. A raiz mínima também recusa FIFO, socket ou dispositivo em `/etc`, no repositório (inclusive
`node_modules`), no `node`, na entrada e nos lançadores.

**N4 — io_uring.** Operações de um anel (`IORING_OP_URING_CMD` com `SOCKET_URING_OP_SETSOCKOPT`, por exemplo) são
executadas pelo kernel sem passar pelo seccomp. Agora `io_uring_setup`, `io_uring_enter` e `io_uring_register` (425–427 em
x86_64 e aarch64) são negados; o lançador confere as três (`EPERM`) e recusa executar se herdar um anel aberto (criado
antes do filtro). O Node 22 não depende de io_uring.

**N5 — rede e IPC entre sessões.** Cada sessão tem namespaces próprios de rede (só `lo`, desligada) e de IPC (filas SysV e
POSIX, memória compartilhada) e não enxerga pastas, FIFOs ou sockets de outra: `/run` é um tmpfs vazio, `/tmp` é só dela,
`/proc` só mostra o namespace dela (com `hidepid=2`).

**N6 — FIFOs e sockets do host.** *Causa:* somente leitura não impede escrever num FIFO nem conectar num socket que já
existem. *Correção (raiz mínima):* o PID 1 monta num tmpfs novo só `/usr` e `/etc` (somente leitura), os links
`/bin`→`usr/bin` etc., o repositório, o `node`, a entrada, os lançadores e `/dev/{null,zero,full,random,urandom}`; troca a
raiz por `pivot_root` e desmonta a antiga. `/tmp` e `/run` são tmpfs novos (as únicas montagens graváveis, conferido);
qualquer outra montagem gravável, `/opt` ou `/home` visíveis, link simbólico no repositório ou arquivo especial reprovam.
O Python do lançador precisa estar em `/usr`. Se a montagem não fechar, nada roda (código 90).

**N7 — teste de `gh` ausente.** O teste usava um `PATH` com `/usr/bin`; no runner, o `gh` real respondia 401. Agora o
`PATH` do teste tem só `git`, `python3` e `sh` (confere que não alcança nenhum `gh`) e espera o erro de execução, não 401.

**N9 — guardiões por texto.** As verificações dos workflows e dos scripts olham só o **código**: comentários de shell
(fora de aspas), comentários e docstrings de Python não contam. A do token passou a ser estrutural (o único comando que
roda o executor começa por `sudo -E env -u LIBERACAO_TOKEN`). Autoteste: uma cópia do repositório com o `env -u` trocado
por um comentário faz a verificação reprovar. *Limite:* outras verificações continuam sendo de texto (casamento de
trechos); um código equivalente escrito de outro jeito reprova (falso positivo), e um código que mantém o trecho mas
muda o efeito em outro lugar não é visto por elas — para isso existem os testes de comportamento do executor.

*Testes (executor_test.py, seção "Auditoria 8"; os casos com a defesa desligada provam que cada teste detecta a falha):*
zumbi com thread viva → contado e reprovado (com a contagem antiga, passava); sessão real com zumbi que escuta um socket
abstrato, criador de processos e daemon que ignora sinais → nenhuma thread da sessão existe depois que a seguinte começa;
com o namespace da sessão desligado, a conferência reprova; sessões simultâneas não alcançam socket abstrato, fila SysV
nem processos uma da outra (com os namespaces desligados, alcançam); FIFO e socket do host em `/opt` → `ENOENT` (com
`/opt` montado somente leitura, a escrita e a conexão funcionam); FIFO no repositório ou em `node_modules` → não monta;
io_uring → `EPERM` na sessão e no processo confiável, anel herdado → lançador recusa (sem o filtro novo, o anel abre);
cópia: rename, hardlink, link, permissão e escrita por descritor aberto antes no checkout não chegam à área (Node e
Python), objeto adulterado no `.git` impede a cópia, cópia/`node_modules`/`node` adulterados são achados no fim, tmpfs
privado invisível para o host; residuais por cgroup/UID/início (tabela sintética e, no runner, processo real).

*Diagnóstico e recuperação:* "encerramento das sessões não confirmado" ou "raiz mínima" indicam problema do ambiente
(kernel/runner) ou um processo que resistiu ao kernel: o job reprova; investigue antes de repetir. "processos de etapas
anteriores não terminaram" ou "Runner.Worker não encontrado": um passo anterior deixou algo que não morre, ou o runner
mudou — não há liberação. "cópia imutável não criada": o `.git` do checkout está inconsistente ou adulterado.

### Nona auditoria: identidade do objeto testado, dependências conferidas, seccomp ampliado, PostgreSQL sem superusuário

**A9-01 — a Central não conseguia validar nenhum patch.** *Causa:* o job `validar` aplicava o patch com
`git apply --index` sem commit; a conferência da oitava auditoria (disco = commit) reprovava sempre. *Alternativas:*
(1) commit temporário; (2) o executor aceitar uma árvore do índice. *Escolhida:* (1), por ser a de menor superfície: o
executor continua testando só commits (identidade imutável por hash) e nada mais muda nele. O passo "Aplicar o patch"
agora faz um commit temporário (só no checkout do job; nunca publicado). O executor recebe `--esperado-patch` (o
arquivo do patch) e `--esperado-patch-sha256` (o sha256 que o validador registrou antes de aplicar) e confere, pelos
objetos do git: o commit em `HEAD` tem a main confiável como **único** pai, o patch tem o sha256 registrado e a árvore
do commit é exatamente a da main com o patch aplicado, recalculada num índice próprio. Commit a mais, conteúdo trocado
depois da validação, outro patch ou outra base reprovam.

**A9-04 — identidade, dependências, node e bytecode.**
- *Identidade:* a CI passa por argumento (o `sudo` do runner descarta o ambiente) o que precisa estar em `HEAD`:
  num PR, `--esperado-pr` com o head do PR (do evento do GitHub): `HEAD` precisa ser o merge de teste com pais
  [main confiável, head do PR] **e** ter a árvore do merge recalculado (`git merge-tree --write-tree`); num push ou
  disparo, `--esperado-commit` com `GITHUB_SHA`. Na CI uma identidade é obrigatória. Árvore e pais vêm do objeto do
  commit conferido pelo hash. `git checkout` de outro commit, mudança de branch ou de referência e merge forjado
  reprovam (o auditor tinha feito um commit com regressão sair aprovado assim).
- *Dependências:* o `node_modules` do checkout não é mais usado. O executor reinstala as dependências a partir do
  `package-lock.json` **da cópia do commit**, com `npm ci --ignore-scripts --offline` (o npm confere o sha512 de cada
  pacote contra o lockfile; nenhum script de instalação roda; nada vem da rede, só do cache que o `npm ci` do host
  deixou, cujo conteúdo é conferido) e depois confere cada pacote instalado contra o lockfile (nome, versão, nenhum a
  mais, nenhum obrigatório a menos). Lockfile com pacote sem integridade reprova. O hash do `node_modules` instalado e
  o do lockfile entram na evidência.
- *Node:* o node da área vem do tarball **oficial** (`nodejs.org`, por TLS), conferido contra o `SHASUMS256.txt`
  oficial e contra o sha256 fixado em `.github/ops/node-referencia.json` (linux-x64 fixado a partir do SHASUMS256.txt
  oficial obtido pelo runner; na CI, sem fixação a execução reprova); o node e o npm do runner
  (graváveis pelo usuário do runner) não entram na área. Sem tarball conferido, reprova; `--node-sem-verificacao`
  existe só fora da CI e marca o node como **não verificado** na evidência.
- *Bytecode e importação:* o executor e a liberação se reexecutam com `-I -B` (sem `PYTHON*`, sem site do usuário, sem
  o diretório atual) e apontam o cache de bytecode para um caminho que não pode existir: um `.pyc` em
  `.github/ops/__pycache__` (válido, com o tamanho e a data do fonte) não é lido. Os módulos carregados precisam ser os
  `.py` da pasta do executor.
- *Evidência (versão 4):* além de commit, árvore, referência e conteúdo: tipo da identidade, SHA esperado, base, pais,
  árvore recalculada, sha256 do patch (Central), sha256 do lockfile, hash das dependências instaladas, node (versão,
  sha256 do tarball e do binário, conferido ou não), versão do Python e hash do executor (cada arquivo carregado).

**A9-05 — superfícies do kernel.** O lançador agora também nega: `unshare`, `setns`, `clone` com qualquer flag de
namespace, `clone3` (com `ENOSYS`: os argumentos ficam num struct que o seccomp não lê, e a glibc volta para `clone`,
que é conferido), `mount`, `umount2`, `pivot_root`, `chroot`, a API nova de montagem (`open_tree`, `move_mount`,
`fsopen`, `fsconfig`, `fsmount`, `fspick`, `mount_setattr`), `userfaultfd`, `bpf`, `perf_event_open` e
`socket`/`socketpair` com `AF_VSOCK`. A ordem é: o root prepara namespaces e montagens (area.py, sem filtro) → confere
→ o lançador instala o filtro e confere cada chamada negada (com argumentos inválidos, para que, sem o filtro, nada
aconteça de fato) e que threads, fork e `AF_UNIX` continuam funcionando → só então executa o código. *Evidência:*
emulação do filtro gerado para x86_64 e aarch64 (inclusive bits altos de 64 bits em `clone`, outra arquitetura → morte
do processo) e execução real (usuário sem privilégio, processo confiável da área, sessão da camada A). *Limites:*
AF_VSOCK é **negado na criação do socket**; a conectividade do vsock através do namespace de rede não foi testada (não
é preciso: nenhum socket vsock pode ser criado). aarch64 só por emulação (não há runner aarch64).

**A9-06 — SQL do repositório como superusuário.** O passo de PostgreSQL 17.11 real rodava as migrations e o teste delas
como `postgres` (superusuário) no host: `COPY ... TO PROGRAM` executaria comandos no runner. Agora o superusuário só
entra pelo socket local para preparar (`.github/ops/pg17/preparar.sql`: os papéis do Supabase e o papel `migracao`,
sem superusuário, sem CREATEROLE, sem BYPASSRLS, com CREATEDB para os bancos descartáveis do teste); o `pg_hba` recusa
o superusuário por TCP; o SQL do repositório roda como `migracao`. O teste confere que não é superusuário e tenta uma
"migração" adversarial (`COPY TO/FROM PROGRAM`, ler arquivo do servidor, `lo_import`, função em C, `plpython3u`,
`file_fdw`, `ALTER SYSTEM`, criar superusuário, `SET ROLE postgres`, ganhar `pg_execute_server_program`, `dblink`): tudo
recusado e nenhum programa roda. Com o superusuário (como antes), o mesmo teste reprova e o programa roda de fato. As 37
verificações das migrations continuam passando sem superusuário.

**A9-07 — dependências imutáveis.** Toda action fixada por SHA completo (o mesmo commit que a tag `v4` usava:
checkout v4.4.0, setup-node v4.4.0, upload-artifact v4.6.2, download-artifact v4.3.0). PyYAML (quando o runner não
tiver) com versão e hashes (`.github/ops/requisitos-ci.txt`, `--require-hashes --only-binary=:all:`). PostgreSQL de teste
e o cliente `pg` por lockfile (`.github/ops/pg17/`); Claude Code por lockfile (`.github/ops/claude-code/`, conferido
contra `CLAUDE_CODE_VERSION`). *Atualização:* trocar a versão no `package.json`, regenerar o lockfile com
`npm install --package-lock-only`, conferir o diff; para uma action, resolver a nova tag com
`git ls-remote https://github.com/actions/<nome> refs/tags/<tag>` e trocar o SHA e o comentário.

**A9-08 — resíduos.** O tmpfs privado do executor é desmontado e o ponto de montagem em `/opt` removido no sucesso, na
falha e na interrupção (`SIGTERM`, `SIGHUP`, `SIGINT` viram saída com limpeza); falhas de limpeza aparecem no relatório
(`limpeza`) e como aviso. As suítes que geram diffs e JSON temporários (validador, política, cenários) usam uma pasta
própria por processo, removida no fim e na interrupção; nada vai para `/tmp` solto e nada de outra execução é tocado.
A limpeza não é condição de isolamento (o tmpfs some com o namespace do executor); por isso a falha dela é aviso, não
reprovação.

**A9-03 — root do host (fora do escopo, limite registrado).** O root do host continua dentro da fronteira de
confiança: ele alcança o namespace privado do executor (`/proc/<pid>/root`) e pode trocar um arquivo da cópia durante a
execução e restaurá-lo (reproduzido pelo auditor). Nada aqui torna a cópia inviolável contra ele. Opções que reduzem a
dependência (não implementadas): rodar a área numa VM descartável ou num runner efêmero dedicado sem `sudo` para os
passos anteriores; não executar nenhum código do PR no host antes do executor (job separado, artefato assinado); medir
a cópia de dentro da área (hash a cada arquivo aberto, por fanotify) — nenhuma resiste a root no mesmo kernel.

**E-1 (fora do escopo).** Rulesets, revisão obrigatória e revisão de code owners não foram alterados; sem eles, nenhum
verde de PR de pessoa é garantia (o PR controla a própria CI).

### Décima auditoria: estado-base dos guardiões, bytecode, encerramento da área, PostgreSQL privado, evidência v4 obrigatória

- **A10-03 (nível 1 inviável na Central):** os guardiões que descrevem *a main* (inventário, critérios do nível 1 com
  o hash revisado, cenários do validador) liam o disco, que na Central já é main + patch: o hash revisado de
  `src/lib/geo.ts` era comparado com o arquivo já alterado e todo patch legítimo do nível 1 era reprovado. Agora, no
  job `validar`, `executar_testes.py guardioes --base-commit <main>` reconstrói o commit-base a partir dos objetos do
  git conferidos pelo hash, num repositório novo cuja árvore precisa ser igual à do commit-base, e roda as suítes
  nele. O commit-base precisa ser HEAD ou o **único pai** de HEAD (o commit temporário do patch); qualquer outra
  relação reprova antes de rodar. Na camada A, o inventário e os cenários do TypeScript usam os mesmos textos do
  commit-base (saída do Python em `paridade.json`). O patch continua classificado pelo validador contra a mesma base e
  executado nas camadas A, B e C. Na CI de PR (sem `--base-commit`) nada muda: um PR que altera um arquivo do nível 1
  ainda precisa atualizar o hash revisado (área de confiança, revisão do dono). Consequência que continua valendo:
  depois que uma correção do nível 1 entra na main, o conteúdo difere do revisado e o arquivo cai para o nível 3 até
  o dono revisar de novo — o nível 1 segue desligado para publicação automática.
- **A10-04 (bytecode e importação):** todo script confiável começa por um cabeçalho que se reexecuta com `-I -B -X
  pycache_prefix=/dev/null/sem-bytecode` antes de importar qualquer módulo do disco (só `os`, congelado no
  interpretador, e `sys`, embutido, vêm antes); o executor chama todo Python filho já com essas opções (`PY_FILHO`) e
  sem variáveis `PYTHON*`; as pastas confiáveis entram no fim de `sys.path` (um `json.py` plantado ao lado não substitui
  a biblioteca padrão). Testado: `.pyc` válido plantado em `__pycache__` (o controle sem proteção mostra que ele
  executa), `PYTHONPATH`, `PYTHONSTARTUP`, módulo homônimo, scripts chamados como `python3 script`, filhos do executor
  e a suíte pelo caminho do autoteste.
- **A10-05 (encerramento):** cada área aberta por `caixa()` fica registrada; sinal ou exceção encerra o grupo do
  unshare (o `--kill-child` leva o PID 1 e o namespace), espera e confere, thread a thread, que nada do namespace
  sobrou (o que sobra recebe SIGKILL e é conferido de novo); o que não dá para conferir vira problema registrado, entra
  na limpeza e reprova. O unshare morre se o executor morrer (inclusive por SIGKILL, `PR_SET_PDEATHSIG`). Um segundo
  sinal não interrompe o encerramento.
- **A10-06 (PostgreSQL de teste):** `.github/ops/pg17/iniciar.sh` cria uma instância privada por execução: pasta e
  socket 0700 fora do `/tmp` compartilhado, porta livre, sem `trust`; o superusuário (o usuário do sistema que rodou o
  script) só entra por `peer` no socket; `migracao` só por TCP local com senha aleatória desta execução
  (`scram-sha-256`), que não aparece no log. `parar.sh` encerra e confere a remoção. *(Refeito na 13ª etapa: usuário do sistema próprio por execução, senha fora do
  ambiente, falha fechada e encerramento esperado — ver A12-07 a A12-09 abaixo.)*
- **A10-07 (liberador):** a liberação exige a evidência v4 completa e coerente com a execução: identidade `pr` com
  esperado, base, pais e árvore iguais aos desta execução; lockfile igual ao do checkout; dependências e executor com
  sha256; node **verificado** com a versão e o sha256 do tarball de referência da main; python igual; os arquivos do
  executor registrados iguais aos da main. Campo ausente, nulo, de outro tipo ou de outro valor: não libera.
- **A10-08 (autoteste do cache):** a adulteração atinge o conteúdo de um pacote obrigatório **identificado pelo
  sha512 do lockfile** (tsx), numa cópia do cache; também pacote ausente e cache vazio. O cache real não é tocado.
- **A10-09 (PyYAML):** a CI baixa só a roda fixada (`pip download --require-hashes --no-deps`, sem instalar nada) e o
  mecanismo a importa por `.github/ops/yaml_fixado.py`: cópia privada conferida pelo sha256, na frente de tudo, versão
  conferida, `yaml` já importado de fora recusado. Sem a roda ou com hash diferente: falha fechada. O PyYAML do sistema
  nunca é usado. Só a parte em Python da roda é carregada (a extensão em C não carrega de dentro do zip). *(13ª etapa,
  A12-04: o download passou a ser por URL fixa com `curl`, sem `pip`; a conferência do sha256 continua no `yaml_fixado.py`.)*
- **A10-10 (ordem das migrações):** migração nova precisa ter data e hora válidas no nome, timestamp único e
  posterior à última migração do repositório **e** à última versão aplicada na produção (`ordem_cronologica` da zona
  `migracoes`, registrada pelo dono a partir de consulta somente leitura); duas migrações novas com o mesmo timestamp
  no mesmo patch são recusadas. Python e TypeScript com a mesma regra e as mesmas mensagens. *(13ª etapa, A12-03: a
  exigência "acima da última do repositório" saiu, porque reprovava toda migração nova; entrou o teto temporal.)*
- **Fora desta etapa:** A10-02 (root do host) e E-1 (CI autoatestada) continuam como descritos acima; A10-11 (node
  do host por `setup-node "22"` e scripts de instalação do `npm ci` do host) fica como pendência separada *(tratado na
  13ª etapa, abaixo)*.

### Décima segunda auditoria (13ª etapa): sudo, interpretador, PATH, PostgreSQL de teste, limpeza e evidência

A 12ª auditoria independente (commit `9663fad`) concluiu "merge: solicitar correções; Central: não aprovada". Cada
achado abaixo traz a causa, a correção, como foi testado e o que continua de fora. "Testado" quer dizer que o teste foi
executado: localmente (container de desenvolvimento, como root e como um usuário comum com sudo criado só para o teste
e removido depois) e/ou na CI real do PR. O que não pôde ser executado está dito como tal.

| Achado | Causa | Correção (arquivos) | Teste (executado) | Limite e risco residual |
|---|---|---|---|---|
| **A12-01** snapshot ilegível pelo usuário do sudo | o snapshot da base ficava no tmpfs privado (0700 do root); `paridade.py` roda como o usuário do sudo e não lia nada: todo patch da Central falhava | `executar_testes.py`: dono do snapshot = usuário do sudo, 0700; só o tmpfs privado do root ganha 0711 (atravessar, sem listar); `setgroups([])` antes de baixar privilégio; data do commit do snapshot = a do commit-base | `executor_test.snapshot_sudo_a12`: falhava no código antigo (4 verificações: modo, leitura, data) e passa (7/7); outro uid recebe EACCES | o root do host continua alcançando o snapshot (A10-02) |
| **A12-02** main vermelha depois de merge e ramo `autofix/*` sem estado-base | `ci.yml` não passava `--base-commit`; o guardião do nível 1 falhava quando o hash revisado diferia do conteúdo | `ci.yml`: `--base-commit $SHA` no `workflow_dispatch`; guardião do nível 1 (Python e TS) trata hash diferente como rebaixamento ao nível 3 | `politica_test` e `guardioes.test.ts` (rebaixamento); `workflow_policy_test` (invariante do `--base-commit`); PR normal e push na main pela CI real | em `pull_request` de ramo de agente, a CI testa o commit de merge (disco); só o `workflow_dispatch` usa o estado-base |
| **A12-03** migração nova legítima reprovada; `29991231235959` aceito | o piso exigia "acima da última do repositório" (toda migração nova falhava); não havia teto | `politica.py`/`politica.ts`/`politica.json`: **teto determinístico** = data do *committer* do commit-base + `teto_dias` (30) dias, calculada com aritmética de calendário inteira (`carimbo_utc`), sem relógio do runner; sem a data do commit-base, recusa | `cenarios.py`: A12-03a `2999…`, A12-03b base+31 dias, A12-03c uma boa e uma a 45 dias → recusadas; duas novas legítimas (1 e 20 dias) e o limite (29 dias) → aceitas; paridade Python/TS | uma migração legítima com mais de 30 dias à frente da base precisa de outro commit-base (falso positivo aceito). Nenhuma migration foi executada na produção |
| **A12-04** código antes do cabeçalho | `python3 script` roda `usercustomize`, `.pth` e `sitecustomize` antes da primeira linha do script | todos os workflows: `PY=/usr/bin/python3 -I -B -X pycache_prefix=/dev/null/sem-bytecode` em **todo** comando Python; `conferir_interpretador.sh` depois de cada checkout (dono root e sem escrita de grupo/outros em toda a cadeia; flags efetivos); PyYAML por URL fixa sem `pip` | `executor_test.interpretador_a12`: reprodução (os três rodam com `python3 script`) e correção (nada roda com `PY`); `workflow_policy_test`: nenhum `python3` solto em nenhum passo | o interpretador do sistema é a base de confiança (root do runner) |
| **A12-05** binário plantado rodava como root | `sudo -E env "PATH=$PATH" python3` levava o PATH do job | workflows: `/usr/bin/sudo -n /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin … $PY`; executor como root filtra o PATH (só pastas do root sem escrita de grupo/outros) e confere interpretador e ferramentas (`git`, `unshare`, `setpriv`, `prlimit`, `mount`, `bash`, `tar`) na etapa 0a; scripts do PostgreSQL fixam o PATH e usam caminhos absolutos | `interpretador_a12`: reprodução (python3 plantado roda como root pelo comando antigo) e correção (git, unshare, node, python3, bash, tar vêm do sistema); `pg17_test`: sudo, python3, od, stat etc. falsos no PATH não são usados | — |
| **A12-06** homônimo no site-packages | `sys.path.append` deixava o site-packages antes das pastas do mecanismo | cabeçalho dos 12 pontos de entrada: buscador no início de `sys.meta_path` resolve por caminho os módulos de `.github/ops` e `tests/seguranca` (fora a biblioteca padrão e `yaml`) | `interpretador_a12`: venv com `politica.py`, `executar_testes.py` e `area.py` falsos no site-packages; reprodução pelo jeito antigo e correção em `validate_patch.py` e `paridade.py` | — |
| **A12-07** fallback silencioso para PGlite | `eval "$(iniciar.sh)"` continuava com `iniciar.sh` falhando; o teste usava PGlite sem URL | `pg17/rodar.sh` (passo da CI): falha na hora, confere o formato da saída antes do `eval`, encerra conferindo; `iniciar.sh` falha fechada e desfaz o que criou, confere versão (17.x) e `data_directory`; teste da migração com `MIG_PG_EXIGE=17`: URL ausente, vazia, inválida, com senha, sem servidor, versão ou porta diferente → erro; imprime o motor usado | `pg17_test` (CI e local): 3 falhas do `iniciar.sh` sem resíduo, `rodar.sh` com `iniciar.sh` quebrado não roda teste, 9 configurações do teste da migração | — |
| **A12-08** execuções simultâneas | mesmo uid: superusuário de uma vira o da outra; senha em `/proc/<pid>/environ` | servidor com **usuário do sistema próprio por execução** (`pgt<8 hex>`, criado e removido com sudo): socket, dados e log 0700 dele, superusuário só por `peer` desse usuário; senha num arquivo 0600 do job e pela entrada padrão (nunca no ambiente nem na linha de comando; URL sem senha); instalação e node do servidor do root | `pg17_test` (duas instâncias ao mesmo tempo): o job não alcança o socket nem vira superusuário (socket e TCP); senha de uma não abre a outra; ambiente do postmaster ilegível e sem a senha; nenhum processo do job com a senha; encerrar uma não derruba a outra; teste da migração inteiro numa com a outra no ar | **limite arquitetural, demonstrado no teste:** duas execuções com o **mesmo usuário do sistema** leem o arquivo de senha uma da outra (0600 protege de outros usuários, não do mesmo) e podem entrar como `migracao` (sem superusuário) na instância alheia. Isolar também isso exige **uma máquina por execução** (corrigido na 14ª etapa, A13-05: um usuário próprio para o cliente não basta, porque o job tem sudo; ver "Requisitos de runner"). No runner hospedado do GitHub cada job tem uma VM própria, então não há outra execução na mesma máquina; num runner autohospedado compartilhado, esse limite vale |
| **A12-09** `parar.sh` com 0 e postmaster vivo | `pg_ctl stop` sem conferir; erro ignorado | `parar.sh`: confere identidade (formato, dono root, marca), SIGINT e **espera** o postmaster sumir (`PGTESTE_PARAR_TIMEOUT`, padrão 20 s), depois SIGKILL em todos os processos do usuário da instância; sobrou processo (zumbi conta) → sai com 1 sem apagar nada; idempotente | `pg17_test`: parada normal; postmaster com SIGSTOP (prazo de 2 s → forçado, nada sobra, dentro do prazo); zumbi do usuário da instância → 1 e nada apagado; sem o zumbi → 0; de novo → 0 | — |
| **A12-10** `/opt/privado-*` depois de SIGKILL | a limpeza dependia de trap; SIGKILL não roda nenhum | ponto de montagem em `/run/nexo-privado-<pid>-<início>-<8 hex>` (na CI, `/opt` é 0777 sem sticky: qualquer usuário renomearia a pasta; `/run` é do root, 0755, e precisa passar por `caminho_confiavel`); `limpar_privadas_orfas()` no início de cada execução: só remove pasta com esse nome, comum (não link), do root, 0700, **vazia**, que não é ponto de montagem e cujo dono (PID com o mesmo início) morreu, com `rmdir` (nunca recursivo) | `executor_test.privadas_orfas_a12`: reprodução (fica depois de SIGKILL) e remoção; execução viva intocada (e o tmpfs dela segue montado); PID reaproveitado; com conteúdo, formato antigo, outro dono, outro modo e link → mantidos; idempotente | pastas no formato antigo (sem identidade) são mantidas e listadas; no runner hospedado elas somem com a VM |
| **A12-11** registros de worktree travados | `git worktree add` interrompido deixa o registro travado ("initializing"), que o `prune` não remove | `cenarios.arvore_temporaria()` em todos os testes: worktree `wt-<pid>-<início>-<8 hex>`; `recuperar_arvores()` (no carregamento de `cenarios`): só remove registro com esse nome, de dono morto, do usuário atual, cuja pasta aponta de volta para o registro | `politica_test.arvores_a12`: SIGKILL durante criação (registro travado, reprodução de que o `prune` não o remove), uso e remoção → recuperados; vivo, nome alheio e vínculo incoerente → intactos; PID reaproveitado; idempotente | o estado "interrompido na criação" é reproduzido gravando a mesma trava do git (não por corrida de tempo) |
| **A12-12** evidência individualmente válida, mas incoerente | o liberador conferia formato, não coerência | `liberar_integridade.py`: esquema exato (campo a mais ou a menos recusa); dependências, lockfile, node (tarball e binário), python, conteúdo e commit iguais aos do relatório da mesma execução; binário do node igual ao oficial fixado (`sha256_binario` em `node-referencia.json`); itens citam arquivos do commit testado; chave JSON duplicada recusada; resumo com o sha256 inteiro (64 dígitos) | `executor_test` (liberador como processo real, resumo recalculado em cada caso): 12 incoerências → continua bloqueado; chave duplicada → erro; controle coerente → libera; comando antigo de 16 dígitos → não libera | — |
| **A10-11** node do host e scripts de dependência | `setup-node "22"`; `npm ci` rodava scripts com o usuário que tem sudo | versão exata `22.24.0` e `conferir-node-host` logo depois (binário, versão, cada arquivo do npm, `bin/npm`/`bin/npx`) contra o tarball oficial; `npm ci --ignore-scripts` em todo workflow; scripts identificados: esbuild, unrs-resolver, fsevents (não precisam rodar: os binários vêm como dependências opcionais), embedded-postgres (links das bibliotecas → `pg17/ligar.mjs`, que só cria links dentro de `native/`), Claude Code (executado pelo binário nativo) | `executor_test`: `conferir_node_host` com tarball montado do node local (igual, npm alterado, binário trocado, versão, `bin/npm` para fora, tarball e binário que não batem); `ligar.mjs` (travessia, alvo fora, destino existente, pasta-link); pacote com `postinstall` não roda com `--ignore-scripts` (reprodução sem a opção) e pacote adulterado depois do lockfile → conteúdo conferido do cache ou `EINTEGRITY` | localmente o nodejs.org não é alcançável: a comparação com o tarball **oficial** só roda na CI |

**Evidência da CI real:** run `51481029460` (commit `8b1ad02`, todos os passos obrigatórios verdes): interpretador
`/usr/bin/python3 3.14.4` conferido; node do host `22.24.0` com o binário oficial (`72e21d49…`) e os 1964 arquivos do npm
conferidos; autoteste 784/0; camadas A (84) e 5b (168) aprovadas; PostgreSQL 17.11 com usuário `pgt…` próprio, teste da
migração 64/0 no motor PostgreSQL e `pg17_test` 57/0 (com o limite de A12-08 demonstrado). Isolamento: run `51481029626`.
Rodadas anteriores falharam e foram corrigidas: `51471262105` (bit de execução do npm), `51471689513` (node da cópia fora
do PATH confiável), `51473370833` (`/opt` 0777), e na rodada seguinte o PATH do liberador e o `npm` do node conferido.
Os "guardiões da main" (passo informativo neste PR, que muda a área de confiança) reprovam porque as suítes antigas
esperam a regra antiga de migrações e o comando antigo; depois do merge, as suítes da main passam a ser estas.

**Não executados (e por quê):** a comparação do node do host com o tarball oficial e a conferência do binário copiado
para o PostgreSQL de teste rodam só na CI (o nodejs.org é bloqueado no ambiente local); o teste contra um runner
autohospedado compartilhado não existe (não há esse runner, e criá-lo não estava autorizado).

**Continua fora desta etapa (não resolvido):** A10-02 (o root do host é a base de confiança) e E-1 (num PR de pessoa,
o próprio PR controla a CI; a barreira independente é a revisão obrigatória do dono, configuração externa não ativa).

### Décima terceira auditoria (14ª etapa): achados A13-01 a A13-09

A 13ª auditoria independente (commit `553631a`) concluiu "merge: solicitar correções; Central: não aprovada", com nove
achados novos. Cada linha diz a causa, a correção, o teste executado e o que continua de fora. Os testes foram executados
localmente (como root e como um usuário comum com sudo criado só para o teste e removido depois, inclusive com `/opt`
0777 e PATH mínimo, como no runner) e na CI real do PR.

| Achado | Causa | Correção (arquivos) | Teste (executado) | Limite e risco residual |
|---|---|---|---|---|
| **A13-01** main vermelha depois do merge de uma correção do nível 1 | os testes exigiam que o arquivo do nível 1 na main fosse a versão revisada (hash) e que os cenários legítimos dele dessem nível 1; depois do merge o arquivo deixa de ser a versão revisada | `cenarios.py` (`nivel1_revisado`, `AncoraAusente`), `politica_test.py`, `paridade.py`: a gramática e os exports valem sempre; com o arquivo fora da versão revisada, os cenários do nível 1 esperam o rebaixamento ao nível 3 e os ancorados num trecho que sumiu ficam suspensos (com o arquivo revisado, âncora ausente é falha). A verificação de integridade do patch não mudou | `politica_test.evolucao_nivel1_a13`: numa cópia da main com uma correção do nível 1 integrada: gramática ok, patch no arquivo → nível 3 (motivo "diferente do revisado"), cenários esperam 3; depois da nova revisão (`sha256_revisado` atualizado) → nível 1; export novo continua fora do nível 1 | depois de cada correção do nível 1 integrada, o arquivo fica no nível 3 (aprovação humana) até o dono revisar de novo, por PR que atualiza `sha256_revisado` em `politica.json` (zona de confiança). Isso é intencional: "revisado" quer dizer revisado por uma pessoa |
| **A13-02** autoteste como root com pastas em `/opt` (0777 no runner) | `BASE_TEMP = "/opt"` e `dir="/opt"` nos testes | `executar_testes.py`: `base_temp()` — fora do modo isolado, como root, uma pasta própria do processo `/run/nexo-trabalho-<pid>-<início>-<8 hex>` (0711 só para atravessar, do root, base conferida; cada pasta dentro dela é 0700), removida no fim do processo (só por ele, nunca por um filho do fork) e pela limpeza de órfãs (dono morto, do root, sem montagem dentro); `executor_test.py`: todas as pastas de trabalho por `E.base_temp()` | `executor_test.trabalho_a13`: pasta em `/run`, do root, 0711; pastas do executor dentro dela; duas execuções simultâneas com pastas distintas; SIGKILL deixa a pasta (reprodução) e a limpeza a remove; viva, de outro dono e com montagem dentro → mantidas; nada novo em `/opt`. A suíte completa rodou com `/opt` 0777 | o autoteste precisa de root (monta namespaces, tmpfs, chroot e baixa privilégio): não dá para rodar sem root. Os testes N6 continuam pondo FIFO e socket em `/opt` de propósito (são o ataque) |
| **A13-03** subprocesso que importa `cenarios` sem o buscador de módulos confiáveis | o buscador (`_Confiaveis`) só estava nos pontos de entrada | `cenarios.py` e `politica.py` instalam o mesmo buscador antes do primeiro import do mecanismo | `executor_test.homonimos_a13`: venv com `politica`, `gramatica_nivel1`, `area`, `executar_testes` e `cenarios` falsos no site-packages e numa pasta posta na frente do `sys.path` por um `.pth`; reprodução pelo jeito antigo; importando `cenarios` ou `politica` direto num subprocesso, todos os módulos vêm do repositório | — |
| **A13-04** `rodar.sh`: o formato aceito antes do `eval` deixava passar `$(...)` | a saída do `iniciar.sh` era código shell (`export ...`) avaliado | `iniciar.sh` imprime dados (`CHAVE=valor`, uma por linha); `ler_saida.sh` lê com lista fechada de chaves, formato estrito por chave, sem repetição, todas presentes, coerência entre campos (socket e senha na pasta, usuário com o id da pasta, porta da URL, binários no `node_modules` dado) e atribui com `printf -v`; nenhum `eval` em nenhum script do PostgreSQL de teste | `pg17_test`: saída legítima aceita; 21 ataques (`$(...)`, crases, `${...}`, `;`, chave extra `PATH`/`LD_PRELOAD`, repetida, ausente, formato antigo, `export` injetado, CR, linha em branco, minúsculas, espaço, campos incoerentes) recusados sem executar nada; `workflow_policy_test`: nenhum `eval` | — |
| **A13-05** especificação do limite de A12-08 | dizia "cliente com usuário próprio, ou runner por execução" | este documento (abaixo, "Requisitos de runner") | — | ver abaixo |
| **A13-06** `parar.sh` removia qualquer `pgt<8 hex>` e não limpava memória compartilhada | autorização só pelo formato do nome; SIGKILL não deixa o PostgreSQL liberar a memória | `iniciar.sh`: registro de identidade `/run/nexo-pg17/<usuário>` (do root, 0600, criação exclusiva) ANTES de qualquer recurso, com a pasta e a execução dona (PID e início); usuário com comentário `nexo-pg17 <pasta>`. `parar.sh`: sem registro coerente nada é removido; dono vivo → só ele ou um descendente encerra; remove a memória POSIX (`/dev/shm/PostgreSQL.*`) e System V (shm, semáforos, filas) cujo dono é o uid da instância, antes do `userdel` (o uid é reaproveitado); confere que nada ficou | `pg17_test`: instância de outra execução viva → 1 e intacta; com o dono morto → removida; usuário `pgt` alheio sem comentário ou com comentário forjado → 1 e o usuário continua; registro de outra pasta → 1; SIGKILL deixa memória do uid (reprodução) e `parar.sh` a remove; memória de outro uid com nome `PostgreSQL.*` e segmento System V alheio intactos | o root do runner (e quem tem sudo) pode forjar o registro: a proteção é contra engano e contra outra execução comum, não contra o root (A10-02) |
| **A13-07** chamadas Python sem todos os parâmetros do PY; site-packages do sistema não conferido | chamadas antigas e `-I` não desligar o site-packages do sistema nem seus `.pth` | `iniciar.sh` (`PY3` com `-I -B -X`), `guardioes.test.ts` (`/usr/bin/python3`), testes Python (`PY`/`PY_T`, com as exceções marcadas no lugar: controles que reproduzem o defeito antigo e comandos que rodam dentro da área); `conferir_interpretador.sh` confere toda pasta do `sys.path` e todo `.pth` nelas (do root, sem escrita de grupo/outros) | `executor_test.site_sistema_a13`: `.pth` 0666 numa pasta do site-packages do sistema → reprova; controle passa. `workflow_policy_test`: nenhum `python3` solto nos workflows | a base de confiança continua sendo o root e o interpretador do sistema |
| **A13-08** itens da evidência sem esquema exato | o esquema fechado cobria a evidência, não cada item | `liberar_integridade.py`: `ESQUEMA_ITENS` por (classe, código) com campos exatos; arquivo vazio para itens globais, arquivo de código alterado pelo patch (lista `alterados` da 5b) e presente no commit para os por arquivo; contagem com os quatro inteiros (sem booleano), falha ≥ 1 e soma que fecha; testes falhos em lista, no máximo a contagem; limite de arquivos com quantidade = lista ordenada e acima do máximo; sem item repetido. O executor grava a contagem sempre como inteiros | `executor_test` (liberador como processo real, resumo recalculado): 18 itens fora do esquema → bloqueado; 2 combinações legítimas de outros códigos → liberam; controle coerente → libera | — |
| **A13-09** passo "Conferir o node" do `validar` sem a condição de patch vazio | a condição do `setup-node` não foi copiada para o passo novo | `ops-autofix.yml`: mesma condição (`steps.patch.outputs.nfiles != '0'`) | `workflow_policy_test.caminhos_validar_a13`: o validador de verdade dá 0 arquivos para diagnóstico e patch vazio e ≥ 1 para patch efetivo; avaliando as condições, nos dois primeiros nenhum passo de node roda e no efetivo `setup-node` e a conferência rodam antes de qualquer uso do node; em todo workflow a conferência tem a mesma condição do `setup-node` | o teste avalia as condições (não roda o workflow no GitHub: disparar workflows não está autorizado) |

#### Requisitos de runner (A12-08 e A13-05)

- O isolamento entre execuções do PostgreSQL de teste vale **entre usuários do sistema diferentes**: o servidor de cada
  execução roda com um usuário próprio, o job não alcança o socket nem vira superusuário, e a senha não passa pelo
  ambiente nem pela linha de comando.
- **Não vale entre duas execuções do mesmo usuário do sistema na mesma máquina.** Elas leem o arquivo de senha uma da
  outra (0600 protege de outros usuários, não do mesmo) e, com a senha, entram como `migracao` na instância alheia (sem
  superusuário, mas podendo criar e apagar bancos). O teste `pg17_test` demonstra isso como limite.
- Dar ao cliente de cada execução um usuário próprio **não basta**: o job tem sudo sem senha, e quem tem sudo lê
  qualquer arquivo e assume qualquer usuário da máquina. A única condição que fecha o risco é **uma máquina por
  execução** (VM ou contêiner descartável, sem outra execução ao mesmo tempo).
- O runner hospedado do GitHub (`ubuntu-latest`, usado em todos os workflows) cumpre isso: cada job tem uma VM própria.
  Um runner autohospedado ou compartilhado **não** cumpre, e não deve rodar estes workflows sem um runner efêmero por job.
- Duas execuções do executor na mesma máquina também se reprovam mutuamente (sessões, PIDs e áreas): falha fechada,
  mas mais um motivo para uma máquina por execução.

#### Encerramento e recuperação (A12-09, A12-10, A12-11, A13-02, A13-06)

- PostgreSQL de teste: `parar.sh <pasta>` encerra (SIGINT, espera, SIGKILL), confere que nenhum processo do usuário da
  instância sobrou, remove a memória compartilhada dele, o usuário, a pasta e por último o registro. Sem registro
  coerente, ou com a execução dona viva e outro processo chamando, não remove nada. Pode ser chamado de novo.
- Pastas do executor: `/run/nexo-privado-*` (pontos de montagem) e `/run/nexo-trabalho-*` (trabalho do root) são
  removidas pela limpeza de órfãs no início de cada execução isolada, só com o dono morto (PID com o mesmo início).
- Worktrees dos testes: `wt-<pid>-<início>-<8 hex>`, recuperados por `cenarios.recuperar_arvores()` só com o dono morto
  e vínculo coerente.

#### Modelo de evidências (A12-12 e A13-08)

A evidência v4 da 5b tem esquema fechado (campos da evidência, da identidade e do node) e cada item tem o esquema do
seu código (tabela `ESQUEMA_ITENS` em `liberar_integridade.py`). O liberador recalcula o resumo (sha256 inteiro), exige
coerência com o relatório da mesma execução (cópia testada, dependências, lockfile, node, python, executor, arquivos
alterados, listas de falhas e inconclusivos) e com o commit testado, e recusa chave JSON duplicada.

### Décima quarta auditoria (15ª etapa): achados A14-01 a A14-04

A 14ª auditoria independente (commit `4037a83`) concluiu "merge: solicitar correções; Central: não aprovada", com quatro
achados novos. A13-01, A13-06 e A13-08 tinham ficado parciais; as correções abaixo fecham o que os achados novos
mostraram. Os testes foram executados localmente (como root, com `/opt` 0777 e PATH mínimo, e como um usuário comum com
sudo criado só para o teste e removido depois) e na CI real do PR, disparada pelo push normal (resultado no relatório da etapa). Este documento não
declara o executor infalível nem o PR aprovado: a aprovação é da próxima auditoria independente.

| Achado | Causa raiz | Correção (arquivos) | Teste (executado) | Limite e risco residual |
|---|---|---|---|---|
| **A14-01** (médio) nome de processo forjado fazia outra execução remover a instância viva do dono | `iniciar.sh` e `parar.sh` liam o PPID (`awk '{print $4}'`) e o início (`cut -f22`) de `/proc/<pid>/stat` separando a linha por espaços; o campo 2 (nome) é escolhido pelo próprio processo e pode ter espaços e `)` | `pg17/proc.sh` (novo): `proc_campos` lê os campos **depois do último `") "`**, valida PID, tipos e quantidade de campos, distingue processo ausente (1) de linha fora do formato (2). `iniciar.sh`: dono, ascendência e início por `proc_campos`, falha fechada. `parar.sh`: registro com exatamente pasta, PID, início e uid (nada a mais); dono vivo só conta se o início E o uid real conferem; ascendência por `proc_campos`, até 4096 passos; linha fora do formato → nada removido. `pg17_test.vivo` e o PPID no teste de fábrica (TS) também pelo último `)` | `pg17_test` (106/0): `proc_campos` com nomes `a) S 1 x`, `x) R 77 1 1 `, `a b c`, `)))`, `( ) ( )` → PPID verdadeiro; PID inexistente → 1; PID inválido → 2. **Reprodução**: o `parar.sh` de `4037a83` chamado por um bash renomeado `a) S <pid do dono> x` remove a instância viva; o atual sai com 1 e a instância continua (também com `a b c`, `x) R 1 1 1`, `)))) `). Registro com uid trocado ou campo a mais → 1, nada removido. PID do dono vivo com outro início (PID reaproveitado) → tratada como órfã e removida. Os testes A13-06 (outra execução viva, usuários alheios, registro de outra pasta, IPC) continuam passando | entre o último `proc_campos` e o `kill` um processo pode morrer e o PID ser reaproveitado; o `kill` é só para processos do uid da instância (usuário próprio de cada execução), então o reaproveitamento não alcança processo de outro usuário. O root do runner pode forjar o registro (A10-02) |
| **A14-02** (baixo) correção do nível 1 que tocava a âncora dos cenários deixava a suíte vermelha mesmo revisada | os cenários do nível 1 substituíam trechos **literais** do `geo.ts` revisado; com o hash atualizado e o trecho ausente, `AncoraAusente` virava falha (política 311/1, guardiões TS 23/28) | **Alternativa B** (escolhida): os cenários deixam de depender do texto do código mutável. `cenarios.trocar_rx` aplica por **estrutura** (primeira função exportada, assinatura, `return` final da função); o ajuste legítimo insere uma declaração antes do `return` final. Com o arquivo revisado, estrutura ausente continua sendo falha (nunca suspensão). A alternativa A (atualizar cenários junto com o hash) foi descartada: exigiria editar testes a cada correção e repetiria o defeito na próxima | `politica_test.evolucao_nivel1_a14`: correção integrada que remove `Math.abs(latitude) <= 90` → patch no nível 3 e cenários do nível 1 aplicáveis, 0 falhas, nenhum suspenso; revisão inválida (hash de outro texto) → continua nível 3; revisão correta → cenários com 0 falhas esperando 1; export novo bloqueado; mudança posterior não revisada → volta ao nível 3. Numa cópia da main com a correção revisada: `politica_test` 312/0 e guardiões TS 28/28. Antes do commit dos cenários novos o mesmo teste falhava (reprodução) | uma correção que mude a **estrutura** (remover a função exportada ou o `return` final) ainda exige atualizar os cenários no mesmo PR da revisão; o teste falha de forma explícita nesse caso |
| **A14-03** (baixo) liberador aceitava combinações que o executor nunca produz e confiava na lista de alterados do relatório | `alterados` vinha do relatório; itens eram ligados às linhas de falhas/inconclusivos só pela contagem; `classe` de outro tipo dava `TypeError` | `liberar_integridade.py`: `alterados_pelo_git` recalcula (main confiável × commit testado, `ls-tree -r -z`, mesma regra de `arquivos_alterados`: blob diferente, novo, apagado, renomeado = apagado + criado, fora de `tests/` e `.github/`) e exige igualdade com o relatório; `classe`/`código` só texto; tipos inesperados → recusa controlada; combinações de `camada_isolada`; cada item corresponde, na mesma posição, à linha que o executor escreve; `comparacao_impossivel` nunca é liberável (o liberador compara pelo git: a execução precisa ser refeita); resumo de 64 hex preservado | `executor_test` (liberador como processo real, resumo recalculado): 6 controles positivos (falha + `arquivos_alterados_durante` global, falha num arquivo + tempo esgotado em outro, arquivo renomeado pelo nome novo, nome com espaço e acento, só o global, alterados durante por arquivo + global) → 0; 20 negativos → 3 sem traceback (limite + falha, comparação + falha, comparação sozinha, comparação + limite, falha e inconclusivo do mesmo arquivo, dois globais, global antes dos itens, fora de ordem, arquivo igual à main listado, alterados a menos, a mais, com `..`, nome antigo de renomeado, texto de outro arquivo, linha a mais, texto global errado, classe lista, código objeto, classe objeto, falhas que não são lista); `conferir_itens` direto com classe/código/arquivo/contagem de outro tipo → motivo, sem exceção | o texto das linhas é conferido pelo prefixo que o executor escreve (o detalhe volátil — PIDs, tempos — fica fora do resumo, como antes) |
| **A14-04** (baixo) a conferência do interpretador executava `.pth` antes de recusá-los | o Python da conferência rodava com o `site` ativo | `conferir_interpretador.sh`: Python com `-I -S -B -X pycache_prefix`; exige `sys.flags.no_site`; `site.getsitepackages()` só calcula as pastas; cada `.pth` é **lido como texto** (dono, modo, pastas que acrescenta); `pyvenv.cfg` ao lado do interpretador do sistema → recusa; o executável conferido é o realpath de `/usr/bin/python3` (o mesmo `PY` dos workflows) | `executor_test.site_a14`: **reprodução** no script de `4037a83` (o `.pth` 0666 cria o marcador); atual: `.pth` 0666 → recusa sem marcador; `.pth` do root com `import` → aprova sem executar; `.pth` escondido de outro dono → recusa; `.pth` que acrescenta pasta externa 0777 ou de outro dono → recusa; do root → aprova; homônimos (`os`, `site`, `stat`, `sitecustomize`, `encodings`) no cwd, `PYTHONPATH` e `PYTHONSTARTUP` → ignorados; `.pth` num venv ativo → não entra; `/usr/pyvenv.cfg` → recusa. `workflow_policy_test`: toda chamada do Python no script tem `-I` e `-S` | linhas `import` de `.pth` do root continuam rodando no `PY` real (sem `-S`): a base de confiança é o root e o interpretador do sistema (A10-02) |

#### Procedimento de recuperação do nível 1 (A13-01 e A14-02)

1. Uma correção num arquivo da lista do nível 1 entra na main por PR revisado (nível 3: aprovação humana).
2. A partir daí o arquivo **não é a versão revisada**: todo patch nele fica no nível 3; os cenários do nível 1 esperam 3.
3. Para voltar ao nível 1, o dono abre um PR que **só** atualiza `sha256_revisado` daquele arquivo em
   `.github/ops/politica.json` (zona de confiança, PR de pessoa, CODEOWNERS), depois de revisar o arquivo inteiro.
4. Esse PR precisa deixar `politica_test` com 0 falhas e os guardiões TS 28/28. Se a correção mudou a estrutura usada
   pelos cenários (função exportada, `return` final), o mesmo PR atualiza `cenarios.py` (zona de confiança). Hash e
   cenários entram juntos; nada recupera o nível 1 sem esse PR.
5. Export novo, assinatura diferente ou import nunca entram no nível 1 (gramática e lista de exports).

#### Validação segura do interpretador (A12-04, A13-07, A14-04)

- Primeiro passo de todo job que roda Python, logo depois do checkout: `bash .github/ops/conferir_interpretador.sh`.
- Cadeia: `/usr/bin/python3` → realpath → cada pasta até `/`: do root, sem escrita de grupo/outros.
- O Python da conferência roda com `-I -S -B -X pycache_prefix=/dev/null/sem-bytecode`: nada de site, `.pth`,
  `sitecustomize`, variáveis `PYTHON*` nem diretório atual. Os `.pth` são lidos como texto, nunca executados.
- Depois, todos os passos usam `PY=/usr/bin/python3 -I -B -X pycache_prefix=/dev/null/sem-bytecode` (o mesmo
  interpretador conferido).

#### Regras de identidade e limpeza de processos (A12-09, A13-06, A14-01)

- `/proc/<pid>/stat`: nunca separar por espaços. Campos depois do último `") "`; linha fora do formato = falha fechada
  (não é processo morto). Implementações: `proc.sh` (shell; parser único desde A15-01), `inicio_do_processo` e `rindex(")")` (Python).
- Identidade de um processo = PID + início (campo 22) e, quando importa, o uid real (`/proc/<pid>/status`).
- Registro de instância: exatamente pasta, PID do dono, início do dono e uid do job; a criação é exclusiva.
- Limpeza: só com registro coerente; dono vivo (mesmo PID, mesmo início, mesmo uid) → só ele ou um descendente;
  `kill` só para processos do uid próprio da instância.

#### Esquema definitivo das evidências (A12-12, A13-08, A14-03)

- Evidência v4: campos fechados (`CAMPOS_EV`, `CAMPOS_IDENT`, `CAMPOS_NODE`), JSON sem chave duplicada, resumo sha256 de
  64 hex, coerente com o relatório da mesma execução e com o commit testado.
- Itens: esquema por (classe, código) em `ESQUEMA_ITENS`; classe e código só texto.
- Arquivos alterados: os do git (main confiável × commit testado); o relatório precisa trazer exatamente os mesmos.
- Combinações aceitas: `limite_arquivos` sozinho; itens por arquivo (no máximo um por arquivo, na ordem dos alterados);
  cada um opcionalmente seguido de um único `arquivos_alterados_durante` global no fim; o global sozinho.
  `comparacao_impossivel` não é liberável.
- Cada item corresponde, na mesma posição, à linha de falhas/inconclusivos que o executor gera.

A integração com o Obsidian não faz parte deste PR e não é declarada concluída aqui; nada deste documento depende dela.

### Correção complementar A10-05 (15ª etapa): sinal perdido e janela de criação da área

Na CI do commit `30a4a10`, o teste A10-05 (duas execuções simultâneas) travou: uma execução não terminou em 90 s
depois do SIGTERM e o autoteste caiu sem resumo.

**Causa (comprovada).** O handler de sinal do Python roda no próximo ponto de checagem do interpretador, e esse ponto
pode cair dentro de uma finalização. A preparação de `caixa()` calcula hashes com `hashlib.sha256(open(p).read())`:
o arquivo solto é fechado pelo coletor, e o CPython descarta em silêncio o erro levantado nessa finalização
(`_PyIOBase_finalize`). O `SystemExit` do SIGTERM sumia, o executor seguia e rodava a área até o tempo dela (120 s).
Evidências: com o executor de `30a4a10`, sob carga, 3 travamentos em 52 rodadas do cenário concorrente; a pilha
(faulthandler) mostra o executor em `caixa → communicate → select` com SIGTERM capturado, nada pendente nem bloqueado;
o sinal chegou durante `hash_arvore`. Isolado: o mesmo laço perde o sinal em 7 de 40 envios com `open().read()` e em
0 de 40 com `with open`.

**Janela de criação (comprovada, sem relação com o travamento).** Um sinal entre o `Popen` e o registro da área (ou
uma falha no registro) deixava o unshare vivo fora de `CAIXAS_ATIVAS`: `caixa()` terminava sem encerrar nem conferir
a área (ela só morria pela morte do executor). Reproduzido com o executor de `30a4a10`.

**Correção (`executar_testes.py`).**
- `ao_sinal`/`instalar_sinais`: o handler de produção anota o sinal (`SINAL_PENDENTE`) e levanta `SystemExit`;
  `conferir_sinal_pendente()` repete o encerramento nos pontos de controle de `caixa()` (início, logo depois do
  registro e a cada 1 s da espera, em fatias de `communicate`, que não perdem saída). Um sinal recebido nunca é esquecido.
- Leituras do executor com fechamento explícito (`ler_bytes`/`ler_texto`, `with open`): nenhuma finalização implícita de
  arquivo no caminho do executor.
- Seção crítica: SIGTERM/SIGHUP/SIGINT bloqueados desde antes do `Popen` até o registro; o sinal fica pendente e é
  tratado já dentro do `try` que encerra e confere a área. A máscara anterior é restaurada (não "desbloqueada"); o filho
  desbloqueia no `preexec` (a máscara passa pelo fork e pelo exec). Falha no registro encerra e confere a área ali mesmo.
  O executor tem uma única thread, então a máscara desta thread decide a entrega do sinal.

**Testes (`executor_test.encerramento_a10`).**
- Sincronização: a marca da área é procurada no argv[0]. Antes, o próprio executor tinha a marca no argumento, a espera
  terminava na hora e o sinal caía num ponto qualquer da preparação.
- 3 rodadas de "uma encerrada, a outra continua" (com a pasta da que continuou intacta); as duas encerradas juntas; duas
  normais.
- Janelas instrumentadas em processo descartável, 2 rodadas cada: sinal durante a criação (entre fork e exec), logo
  depois do `Popen`, logo depois do registro, sinais repetidos, sinal descartado numa finalização, falha na criação,
  falha no filho antes do exec, falha no registro. Em todas: área encerrada e conferida dentro de `caixa()`, máscara
  restaurada, nada vivo, nenhuma pasta sobrando.
- Reprodução no executor de `30a4a10` (quando o commit está no checkout): área viva fora do registro e sinal descartado
  rodando a área até o fim do tempo.
- Execução que não termina continua sendo falha: o teste registra o diagnóstico (PID, PID pai, estado e wchan,
  pilha Python por faulthandler, descendentes, marcados vivos, pastas da área e o resultado da limpeza) e segue.

**Limites.** Outros finalizadores (por exemplo `__del__` de objetos de terceiros) também podem descartar o erro do
sinal; isso fica coberto pelo sinal anotado, que encerra no próximo ponto de controle (no máximo 1 s durante a espera
da área). Fora de `caixa()`, o ponto de controle seguinte é o fim do executor (o `finally` de `main`).

### Décima quinta auditoria (16ª etapa): achados A15-01 a A15-05

A 15ª auditoria independente (commit `a0b61a9`) confirmou as correções A14-01 a A14-04 e A10-05 e pediu correções por
cinco achados novos (três baixos, dois informativos). Abaixo, para cada um: causa, correção, testes e limites. Os
testes foram executados localmente; a publicação na branch depende de autorização separada.

| Achado | Causa raiz | Correção (arquivos) | Teste (executado) | Limite |
|---|---|---|---|---|
| **A15-01** contagem de processos restantes enganável pelo nome | `contar()` no script do PID 1 da área lia `/proc/<pid>/task/<tid>/stat` com `read` (só a primeira linha); um nome com quebra de linha (`x) Z \n`) fazia o processo parecer zumbi. A correção A14-01 cobriu os scripts do PostgreSQL de teste, não o script embutido no executor | `.github/ops/proc.sh` (movido de `pg17/`): **parser único** (`proc_ler_stat`, `proc_campos`, leitura do arquivo inteiro com `$(< …)`); o executor põe o arquivo da pasta confiável no começo do `SCRIPT_PID1`; `contar()` e a espera da fábrica usam o parser; stat ilegível ou fora do formato **conta** (falha fechada). `proc.sh` entra na identidade do executor e na lista obrigatória do liberador | `executor_test.contar_a15`: 8 nomes (espaços, parênteses, `) `, quebra, espaços + quebras, bytes incomuns, só quebras, controle), 2 processos cada → os 2 contados e reprovado; reprodução no executor de `a0b61a9` (o nome com quebra some e aprova); unidade do parser (PID inválido, ausente, sem `) `, curto, de outro id, vazio, ilegível; 200 processos que terminam durante a leitura); detector de leitura ingênua em todos os `.sh`, no script da área e nos workflows | `/proc/<pid>/status` continua lido por linha em `area.py` e `parar.sh`: o kernel escapa a quebra de linha no campo `Name` |
| **A15-02** liberador recusava evidências legítimas | (a) a evidência cita arquivos **apagados** (e o nome antigo de renomeados), que o executor roda sozinhos, e o liberador exigia o arquivo no commit testado; (b) `evidencia_canonica` ordena os itens (o global `arquivos_alterados_durante`, de arquivo vazio, vem **primeiro**) e o liberador o exigia no fim | `executar_testes.chave_canonica_item` (a ordem canônica, contrato único); `liberar_integridade.py`: arquivo do item existe no commit testado **ou** na main confiável (ambos pelo git); ordem dos itens = ordem canônica; combinações como conjunto; cada item ligado à linha do relatório na **ordem de produção** de `camada_isolada` | `executor_test.contrato_real_a15`: evidência produzida pelo executor **de verdade** num patch que altera, apaga e renomeia (mais o global) → aceita; 8 adulterações dela → recusadas. Fixtures do processo real: apagado, vários apagados, renomeado (origem e destino), combinação com global → liberam; apagado inventado, relatório sem o apagado, sem a origem da renomeação, destino inventado, `./`, traversal, global ausente, linhas trocadas → bloqueado | renomear = apagar + criar (é o que o git e o executor fazem); não há status de renomeação no relatório para confiar |
| **A15-03** nível 1 aceitava código funcionalmente inseguro | a gramática provava ausência de efeitos colaterais, não custo nem comportamento | `gramatica_nivel1.py` e `politica.ts` (mesmas regras e mensagens): **expressões regulares** só num subconjunto de custo previsível (ver abaixo); **sem recursão** (grafo de chamadas sem ciclo); `match` só com expressão regular literal; **garantias funcionais** por arquivo (`retornos_exigidos` em `politica.json`): o retorno validado precisa aparecer token a token e nenhum objeto literal pode existir fora dele | `casos-gramatica.json` (+38 casos, paridade Python × TS): aninhados, alternativa ambígua repetida, `{n,}` em grupo, ilimitados encadeados (inclusive através de grupo e com flag i), referência, lookahead, lookbehind, nome, `\p`, flag g, preguiçoso, `{1,101}`, 201 caracteres, 13 quantificadores; recursão direta e indireta; `match` com texto; validação de latitude ou longitude removida, faixa alterada, `\|\| true`, objeto fora da validação, objeto em `const`, outros valores no retorno → recusa; positivos continuam no nível 1. Cenários `N1.13a`–`N1.13g` (nível 3). `tests/unit.test.ts`: faixas, limites, NaN, Infinity, 400 dígitos e entradas de 100 mil caracteres em tempo limitado | ver "Subconjunto do nível 1" |
| **A15-04** sinal no fim do executor não reprovava | depois de `modo_isolado`, o `main()` não conferia `SINAL_PENDENTE` | `executar_testes.main`: etapa final com SIGTERM/SIGHUP/SIGINT bloqueados; `sinal_recebido()` (anotado ou pendente) antes de gravar e de novo logo antes de sair; com sinal: relatório reprovado com a camada "encerramento do executor" e código `128 + sinal` | `executor_test.sinal_final_a15` (processo real do `main()`): sem sinal → 0; SIGTERM descartado depois da última `caixa()`, SIGTERM no resultado, SIGHUP, SIGINT, repetidos, SIGTERM na gravação → 143/129/130 e reprovado; SIGTERM na limpeza → 143 sem aprovado; reprodução no executor de `a0b61a9` (sai com 0 e grava aprovado) | um sinal que chega depois da última conferência, com o resultado já gravado, não muda o resultado (só falta a saída do processo) |
| **A15-05** timeout do job colado na duração | job de ~24 min com limite de 25 | `ci.yml`: job com 40 min; limite próprio nos passos pesados (guardiões da main 8, da branch 12, testes isolados 25, PostgreSQL 17 10); os timeouts internos dos testes não mudaram | `workflow_policy_test`: limites presentes e menores que o do job; nenhum passo desliga a falha por tempo (só o guardião informativo da main tem `continue-on-error`) | a CI real só roda com o push autorizado |

#### Regressões encontradas durante a 16ª etapa (A16-01, A16-02)

- **A16-02 (encontrada e corrigida):** a primeira versão de A15-04 bloqueava os sinais na etapa final do `main()` e
  não restaurava a máscara. O autoteste chama `main()` no mesmo processo, e todo processo que ele criava depois
  herdava SIGTERM, SIGHUP e SIGINT bloqueados. A suíte completa mostrou isso: o encerramento A10-05, o A9-08 e o
  A16-01 ignoraram os sinais. Correção: a máscara anterior volta antes do `sys.exit`, e os sinais pendentes já
  registrados no resultado são consumidos para o código de saída ser o decidido. Teste: depois de cada `main()` no
  mesmo processo, nenhum sinal de encerramento fica bloqueado.
- **A16-01 (endurecimento preventivo):**
  - O que ela endurece: as suítes de teste do host (`politica_test.py`, `validate_patch_test.py`, `cenarios.py`)
    transformavam SIGTERM e SIGHUP em `SystemExit`, sujeito ao mesmo descarte do A10-05. Agora o handler arma um
    SIGALRM de 15 s, que remove a pasta temporária e sai com 128 + sinal. O teste A9-08 registra a pilha
    (faulthandler) em vez de derrubar o autoteste.
  - Por que surgiu: a primeira falha da suíte foi atribuída a essa causa antes de a A16-02 ser encontrada. A causa
    real daquela falha era a A16-02.
  - Teste: um SIGTERM descartado numa finalização sai pelo SIGALRM e limpa.

### Décima sexta auditoria (17ª etapa): achados A16-03 a A16-07

A 16ª auditoria independente (commit `9192fd9`) reprovou o A15-03 e encontrou cinco achados novos. Abaixo, para cada
um: causa, correção, testes e limites. Os testes foram executados localmente; a publicação depende de autorização
separada. As subseções seguintes descrevem o estado atual de cada mecanismo.

| Achado | Causa raiz | Correção (arquivos) | Teste (executado) | Limite |
|---|---|---|---|---|
| **A16-07** (alta) código escondido da gramática | a gramática recebia o texto normalizado (U+2028/U+2029 → espaço, CR apagado) e o lexer só terminava `//` em LF; o JavaScript termina linha em LF, CR, U+2028 e U+2029 | `gramatica_nivel1.py` e `politica.ts`: análise sobre o texto bruto; CR solto, U+2028, U+2029 e `<!--`/`-->` recusados em qualquer lugar; só ASCII visível fora de comentários; `politica.py`/`politica.ts`: `bruto` no inventário e arquivo reconstruído do patch bruto; normalização troca os terminadores por LF; leitura sem tradução de CR | `casos-gramatica.json` (+24 casos léxicos, inclusive o ataque exato), cenários `N1.14a`–`N1.14f` pelo validador real (nível 3), CRLF e LF legítimos no nível 1 | caracteres não ASCII em string ou expressão regular do nível 1 são recusados mesmo quando inofensivos |
| **A16-05** (alta) custo de regex, tamanho de entrada e garantias funcionais | Glushkov só olhava quantificadores ilimitados; `\S`/`[^\s]` não incluíam o não ASCII; nenhum limite de entrada; garantia funcional cobria só a faixa | ver "Subconjunto do nível 1": repetições finitas expandidas, determinismo dentro de repetição, ambiguidade acumulada até 4, modelo Unicode do JavaScript; regras de custo (sem `+`, sem `for` aninhado, sem cadeia de funções); `geo.ts`: `text.length > 2048 → null` primeiro; `politica.json`: trecho exigido = `parseCoords` inteira | +53 casos (regex, custo, garantias; paridade Python × TS sem divergência), cenários `N1.15a`–`N1.15i`, variantes V1–V9 da auditoria recusadas, `tests/unit.test.ts` com o limite, a unidade UTF-16 e os piores casos | o subconjunto tem custo quadrático no tamanho do texto; a correção do parse depende da revisão humana do trecho |
| **A16-03** (média) processo que troca de thread some da contagem | `contar()` listava `/proc/<pid>/task` e lia cada thread: com a principal zumbi e cada thread criando a sucessora e saindo, só sobravam threads já mortas na listagem | `proc.sh`: `proc_threads` (campo `Threads:` do kernel); `contar()` conta se a principal está viva, se o kernel dá mais de uma thread ou se alguma thread listada está viva | `contar_a16`: o ataque em C (estático) reprova 5 de 5; processo simples, várias threads, principal saindo antes, dois atacantes, processos que somem (sem falso positivo), duas áreas concorrentes; reprodução em `9192fd9` (aprovado 3 de 3) | depende do namespace de PID da área (já exigido) |
| **A16-04** (média, latente) nomes não ASCII em `manifesto()` | `git ls-tree` sem `-z` devolve nomes entre aspas com escapes octais | `executar_testes.arvore_git`: único leitor, `-z`, bytes, `os.fsdecode`; `manifesto()` e `conteudo_do_commit()` usam ele | `contrato_real_a16`: acentos, espaço, tabulação, aspas, apóstrofo, colchetes, parênteses, hífen no começo, NFC × NFD, novo, modificado, apagado, renomeado, renomeado com mudança; executor real = liberador; 8 adulterações recusadas; quebra de linha recusada explicitamente | nome com quebra de linha não é liberável |
| **A16-06** (baixa) máscara bloqueada depois de exceção | a restauração da máscara só existia no caminho normal | `executar_testes.main`: etapa final em `try`; exceção → `restaurar_mascara_sem_interromper` (máscara exata, pendentes anotados, handlers de volta) e a exceção original segue | `mascara_a16`: 12 cenários no mesmo processo (normal, TERM, HUP, INT, exceção antes/durante/depois da gravação, falha na limpeza, sinal pendente com exceção, máscaras iniciais vazia/com TERM/com vários, `main()` 5 vezes), com o filho criado depois herdando a máscara; reprodução em `9192fd9` | só a thread principal troca handler (é onde `main()` roda) |

### Décima sétima auditoria (18ª etapa): achados A17-01 a A17-03

A 17ª auditoria independente (commit `f071da9`) aprovou A16-04, A16-06 e A16-07, deu A16-03 como parcial e reprovou
A16-05, com três achados novos. As aprovações anteriores ficam como estão; abaixo, só o que mudou.

| Achado | Causa raiz | Correção (arquivos) | Teste (executado) | Limite |
|---|---|---|---|---|
| **A17-01** (alta) regex catastrófica no nível 1 com `[^]` | o analisador lia `]` logo depois de `[` ou `[^` como literal (regra do Python); no JavaScript ele fecha a classe: `[]` não casa nada e `[^]` casa qualquer caractere, então `/[^]*][^]*]…x/` era visto sem repetição | `gramatica_nivel1.py` e `politica.ts`: `[]`, `[^]` e `]` no começo de uma classe são **recusados** (não reinterpretados); `]` escapado (`[\]a]`) continua literal | +19 casos (paridade sem divergência); cenários `N1.16a`/`N1.16b` pelo validador real (nível 3); o patch da auditoria dá nível 1 em `f071da9` e nível 3 agora | uma regex legítima com `]` no começo da classe precisa escapá-lo |
| **A17-02** (média) módulo grande e execução na importação | o limite de 2048 protegia só a entrada de `parseCoords`; o topo do módulo aceitava qualquer expressão da gramática (chamada, `match`) e strings de qualquer tamanho | **arquivo** de até 8192 bytes UTF-8, conferido antes de qualquer análise; **texto** entre aspas de até 200 caracteres; **topo do módulo só com dado literal** (lista positiva: número, texto, expressão regular literal, `null`, `true`, `false`, sinal de menos unário e listas deles) | +24 casos (no limite e um acima, em bytes e com acento; 290 mil; template; objeto; lista; chamada; `match`; nome; operador; agrupamento; constantes e funções legítimas); cenários `N1.16c`–`N1.16f` (nível 3) e "constante de dado no topo" (nível 1); recusa de módulo de 2 milhões de caracteres em 0,15 ms no Python e menos de 200 ms (teto do teste) no TS | constantes de topo não são visíveis dentro das funções do nível 1 |
| **A17-03** (média) processo que troca de processo escapa | `contar()` percorre `/proc` processo a processo; num laço de `fork()` em que o pai sai, o filho nasce depois da listagem e o pai já sumiu quando é lido | `executar_testes.py` (script do PID 1): `area_vazia()` pergunta ao kernel com `kill(-1, 0)`, que alcança todo processo do namespace de PID menos o PID 1 numa operação só; só `ESRCH` ("No such process") prova a área vazia; qualquer outra resposta conta como processo vivo | `contar_a17`: troca de processo em C e em Python reprovada 5 de 5; processo simples, pai com um filho, vários filhos, vários níveis, pai que sai logo, daemon, zumbi de pai vivo, dois atacantes → reprovados; zumbi órfão, processos que somem e execução limpa → aprovados; duas áreas concorrentes com processo do host; `area_vazia` com permissão negada ou resposta inesperada → não vazia; reprodução em `f071da9` (aprovado) | depende de o PID 1 ser root dentro do namespace (é) |

### Décima oitava auditoria (19ª etapa): achados A18-01 e A18-02

A 18ª auditoria independente (commit `f2da514`) aprovou A17-02 e A17-03 e deu A17-01 como parcial. Achou também dois
problemas novos nas faixas de classe: um fuzz diferencial contra o V8 deu 88 divergências.

| Achado | Causa raiz | Correção | Teste (executado) | Limite |
|---|---|---|---|---|
| **A18-01** (alta) faixa com extremo escapado lida como itens soltos | no JavaScript sem a flag `u` (anexo B), `[\--z]`, `[!-\/]` e `[\]-a]` são **faixas**; o modelo lia o escape, o `-` e o outro caractere separados, e a regex catastrófica ficava sem repetição ambígua | `gramatica_nivel1.py` e `politica.ts`: faixa cujo extremo é um escape é **recusada** (escape seguido de `-` que não fecha a classe, ou `-` seguido de `\`), não reinterpretada | o ataque da auditoria e 2 variantes em `geo.ts` (nível 3 pelo validador real: cenários `N1.17a`/`N1.17b`); +25 casos de gramática com paridade | um `-` literal ao lado de um escape precisa vir no fim da classe ou escapado |
| **A18-02** (baixa) faixa inválida no V8 aceita | `[a-\$]` dá "Range out of order" no V8 e o modelo aceitava | a mesma regra (o extremo final escapado é recusado); faixa invertida sem escape já era recusada | cenário `N1.17c`; regressão diferencial | — |
| (achado do próprio teste diferencial) classe negada com a flag `i` | o modelo dobrava maiúsculas e minúsculas DEPOIS da negação: `[^z]/i` era modelado como casando `z` e `Z` (o V8 não casa nenhum); era só superestimação, mas o teste exige igualdade no ASCII | com a flag `i`, a dobra vem antes da negação | regressão diferencial | — |

#### Regressão diferencial contra o V8 (permanente)

`tests/seguranca/regex_v8.py` (chamado por `politica_test.py`, que roda nos guardiões da própria branch na CI) gera um
corpus **determinístico** de classes: o gerador da 18ª auditoria (semente 18), todas as combinações de 1 e 2 elementos
de um alfabeto de 77 itens (letras, dígitos, pontuação, escapes de classe e de pontuação, faixas prontas) e 12 mil
classes aleatórias de 3 a 6 elementos (semente 19), mais os casos mínimos de A17-01, A18-01 e A18-02. São 39.540 casos
(as classes sem flag e um quarto delas também com a flag `i`); o tamanho e o sha256 do corpus ficam fixos no teste, que
reprova se alguém reduzir os casos. Para cada caso:
- o Python (`modelo_classe`) e o TypeScript (`analisarClasseRegex`) precisam dar a mesma decisão, mensagem e conjunto;
- uma classe aceita pelos dois precisa compilar no V8 do node do projeto (Node v22.24.0, V8 12.4.254.21), e o
  conjunto real (cada caractere ASCII testado com `/^classe$/`, mais 15 caracteres fora do ASCII representativos, entre
  eles U+00A0, U+2028, U+FEFF, U+212A e U+017F) precisa ser **igual** ao modelado no ASCII; fora do ASCII, o modelo pode
  prever mais (é conservador), nunca menos;
- uma classe recusada pelos dois é permitida (recusa conservadora), qualquer que seja o V8.

O lado TypeScript/V8 roda num processo próprio (`node --max-old-space-size=512`, limite de 600 s; leva cerca de 4 s);
tempo esgotado, node ausente ou tsx ausente fazem o teste **falhar**, nunca pular. Só se testam textos de um caractere,
então nenhuma expressão regular longa é executada. Resultado atual: 30.532 classes aceitas, 0 divergências; no
analisador de `f2da514`, o gerador da 18ª auditoria dá as mesmas 88 divergências que ela relatou.

Limite: o teste cobre classes isoladas (o ponto em que o modelo e o JavaScript já divergiram), não regex completas; a
ambiguidade e o custo das regex completas continuam cobertos pelas regras e casos das etapas anteriores.

### Décima nona auditoria (20ª etapa): achados A19-01 a A19-03

A 19ª auditoria independente (commit `04ea56f`) aprovou A18-01, A18-02 e a integridade do teste diferencial, mas
mostrou que o nível 1 não limitava o custo **somado** das execuções de regex.

| Achado | Causa raiz | Correção | Teste (executado) | Limite |
|---|---|---|---|---|
| **A19-01** (alta) custo agregado de regex | o código novo do nível 1 podia executar regex aceitas (cada uma com custo quadrático limitado) em função auxiliar chamada muitas vezes dentro de `for`: 12 regex × 100 chamadas × 16 cópias de `t` levaram 167,8 s | **fora do trecho revisado** (`retornos_exigidos`), o código novo não tem nenhuma expressão regular literal nem chamada de `match`, `test`, `toUpperCase` ou `toLowerCase`, inclusive em funções auxiliares e constantes de topo; as quatro regex de `geo.ts` ficam só dentro do trecho revisado | o patch da auditoria guardado em `tests/seguranca/ataque-a19-01.json` e o cenário `N1.18a` (nível 3 pelo validador real, sem executar o ataque); `N1.18c`/`N1.18d`; +35 casos de gramática com paridade | o código novo do nível 1 não pode usar regex nem conversão de caixa |
| **A19-02** (média) `toUpperCase` aumenta o texto depois do limite | `"ΐ".toUpperCase()` tem 3 unidades UTF-16, então 2048 viravam 6144 depois da conferência | `toUpperCase` e `toLowerCase` fora do trecho revisado são recusados; dentro dele não há conversão de caixa, e o limite de 2048 é conferido **de novo** depois de `decodeURIComponent`, imediatamente antes das regex (`decodeURIComponent` e `trim` só encurtam o texto) | cenário `N1.18b`; `tests/unit.test.ts` (ΐ × 2048 e × 2049, `%41` × 682) | — |
| **A19-03** (baixa) hash do corpus na mesma pasta do gerador | uma mudança coordenada em `tests/` passaria | não corrigido por cópia do hash em outra pasta do mesmo repositório: a proteção real é a revisão independente de `tests/`, que depende do E-1 | — | pendência estrutural ligada ao E-1 |

Os outros métodos que executam regex ou convertem caixa (`exec`, `search`, `replace`, `matchAll`,
`toLocaleUpperCase`, `RegExp`) já ficam fora da lista positiva de métodos e globais, e a gramática só aceita
chamar um método diretamente (`nome.método(...)`): sem acesso calculado, alias, desestruturação ou optional
chaining. Por isso a regra fora do trecho revisado só precisa cobrir as regex literais e os quatro métodos
permitidos. Sem trecho revisado (entrada sem `retornos_exigidos`), a regra vale para o arquivo inteiro.

### Vigésima oitava auditoria (29ª etapa): A28-01, A28-02, A28-04 e A28-05

A 28ª auditoria independente (`74efef9`, PARCIAL) aprovou a A27-01 e a ordem do portão nos seis jobs e encontrou:

**A28-01 (execução e sudo contornáveis).** A lista positiva só olhava as linhas dos `run`; `defaults.run.shell`,
`container`, `services`, `shell` de passo, execução escondida em `node -e`/`$PY -c`, arquivo criado durante a execução,
`git -c alias`, comando montado por `printf`, e (nos `ops-*`) sudo montado por variáveis passavam. Agora:

- `problemas_estrutura`: nenhum `defaults` (workflow ou job), `container`, `services`, `strategy`, `uses` de job ou
  `shell` de passo em nenhum workflow; `runs-on` só `ubuntu-latest`; nenhuma variável que mude o que o shell, o git, o
  node ou o Python executam (`BASH_ENV`, `ENV`, `GIT_*`, `LD_*`, `NODE_*`, `PYTHON*`, `PATH`, `HOME`, `TMPDIR`…) em nenhum
  nível de nenhum workflow; no `ci.yml`, topo, chaves de job e de passo, checkout e `env` de cada passo por lista
  positiva, e nada grava em `GITHUB_ENV`/`GITHUB_PATH`;
- `problemas_execucao_ci`: no `ci.yml` só os comandos de `COMANDOS_CI`; toda linha (também dentro de `$( )`) que chama
  interpretador (`bash`, `sh`, `$PY`, `node`, `npm`, `curl`, `env`, `xargs`, `command`, `timeout`…), executa arquivo por
  caminho ou monta comando precisa ser exatamente uma das linhas de `EXECUCOES_CI` do próprio job; `git` sem `-c`,
  `config`, `alias.`, `--exec-path`;
- `problemas_manifesto`: os cinco workflows, inclusive os `ops-*` (que esta etapa não altera), são exatamente os de
  `tests/seguranca/workflows-aprovados.json` — hash canônico do nível do workflow, de cada job (sem os passos) e de cada
  passo. Qualquer passo novo, alterado ou removido reprova; o manifesto é gerado por
  `workflow_policy_test.py --manifesto` e revisado junto com a mudança. Nos `ops-*` o manifesto é a barreira (a análise
  de comandos daria falsos positivos ali); os 8 usos de artefato do `ops-autofix` continuam por lista positiva exata.

**A28-02 (origem e portão só "iguais entre os jobs").** Agora origem, portão (com `env: SHA` só da saída da origem) e
checkout são comparados com o texto aprovado (`ORIGEM_RUN`, `PORTAO_RUN`, `CHECKOUT_CI`). 19 mutações reprovam, entre
elas: origem sempre "pessoa", checkout com outro `ref`/repositório/credencial, SHA do head do PR, de arquivo ou igual ao
commit testado, portão alterado, `BASH_ENV`/`GIT_CONFIG_GLOBAL`/`GIT_EXEC_PATH`/`NODE_OPTIONS`/`LD_PRELOAD` em qualquer
nível, variável nova no `env`, `runs-on` self-hosted, `strategy`, `concurrency`.

**A28-04 (portão comparava conteúdo resolvido).** O portão (o mesmo texto nos seis jobs) compara agora os registros da
árvore do git (`git ls-tree -r -t`: caminho, tipo, modo e objeto) do commit confiável e do commit testado; link
simbólico ou submódulo na área de confiança reprova (na referência, no commit testado e no disco, para agente e para
pessoa); o disco precisa ser exatamente o commit (`git status --porcelain --untracked-files=all --ignored=matching`).
`portao_arvore_29` executa o texto aprovado num repositório descartável: link, pasta trocada por link, modo 100644↔100755,
tipo trocado, caminho novo, conteúdo, remoção e sujeira no disco fazem o agente reprovar; sem diferença ele passa.

**A28-05 (bytecode do root no checkout).** Chamadas Python do autoteste sem `-B` (a que importava `.github/ops` criava
`__pycache__` do root). Todas as chamadas `python3 -I` do autoteste passam a usar `-B`; o autoteste confere no fim que
nenhum `__pycache__`/`.pyc` novo apareceu no checkout, e o executor registra a camada `3c` (nenhum bytecode criado
pelo autoteste como root).

**A27-02** continua fora desta etapa (bloqueio da Central).

### Vigésima sétima auditoria (28ª etapa): A27-01, A27-03 e A27-04

A 27ª auditoria independente (`f9c473d`, PARCIAL, sem achado alto ou crítico) registrou A27-01 a A27-04.

**A27-01 (corrida na camada 3b).** A 3b conferia um caminho e depois chamava `lchown` no mesmo caminho: entre as duas
operações, um processo do usuário do runner podia trocar a pasta `xx/` por um link e fazer um arquivo do root de fora de
`.git/objects` mudar de dono. A 3b agora não resolve caminho nenhum depois de conferir:

1. a pasta de objetos é aberta componente a componente a partir de `/`, com `O_NOFOLLOW` em cada nível;
2. levantamento relativo a descritores: identidade (dispositivo, inode, tipo, dono, vínculos, tamanho) das pastas `xx/`
   e de toda entrada do root; o que já existia antes do autoteste (mesmo dispositivo e inode) fica de fora, intocado;
3. elegível é só pasta `xx/` e arquivo comum `xx/<38 hex>` com um único vínculo; qualquer outra entrada nova do root
   reprova sem alterar nada;
4. conferência de TUDO antes de qualquer alteração: cada pasta aberta com `O_DIRECTORY|O_NOFOLLOW`, cada arquivo com
   `O_PATH|O_NOFOLLOW` (abrir não tem efeito), o descritor precisa ter a mesma identidade do levantamento, o arquivo é
   reaberto pelo próprio descritor só para leitura e o conteúdo precisa ser um objeto do git cujo SHA-1 é o nome;
   qualquer divergência fecha tudo e nada muda de dono;
5. `fchown` só nos descritores conferidos, arquivos antes das pastas. Uma troca de caminho depois da conferência não
   muda o alvo. Permissões nunca mudam.

Teste `corrida_3b_28` no autoteste: trocas entre o levantamento e a conferência (link simbólico, outro arquivo, outra
pasta, pasta com hardlinks dos mesmos arquivos, hardlink de arquivo estranho, conteúdo alterado no mesmo inode, pasta de
objetos e componente do caminho trocados por link), hardlink já presente com objeto válido, nomes e conteúdos inválidos,
troca depois da conferência, duas execuções seguidas com `git fsck`, e um atacante real e concorrente (como o usuário dono
do `.git`) trocando as pastas por links para cópias do root enquanto a 3b roda. Seis mutações do executor (alteração por
caminho, sem conferir identidade do arquivo ou da pasta, sem conferir o conteúdo, seguindo links, aceitando hardlink)
são detectadas.

**A27-03 (portão no `tipos`).** Em todos os jobs que executam algo da branch, inclusive `tipos`, o portão é o 4º passo:
antes dele só checkout, conferência do interpretador e origem confiável (idênticos entre os jobs); depois dele, nos jobs
que usam os arquivos da branch (`tipos`, `isolado`, `pg17`), o disco volta a ser o commit testado; só então `setup-node`,
`npm ci`, scripts e configurações da branch. `workflow_policy_test` exige isso (`problemas_portao`) e dez mutações
reprovam (portão removido, depois do typecheck, depois do lint, script/npm/node/setup-node antes dele, sem a volta ao
disco, portão alterado, duplicado).

**Complemento da A27-03 (verificação final antes da publicação).** A primeira versão ainda executava
`.github/ops/conferir_interpretador.sh` lido do disco da branch, antes do portão, em todos os jobs. Agora a ordem em todo
job do `ci.yml` é:

1. checkout (ação fixada por SHA, sem credencial salva);
2. origem confiável (linhas do próprio `ci.yml`, só `git` e shell, sem executar arquivo do repositório);
3. portão (idem);
4. nos jobs `tipos`, `isolado` e `pg17`, o disco volta a ser o commit testado;
5. conferência do interpretador (A12-04) pelo script do **commit confiável**: o SHA vem só da saída da origem e precisa
   ser 40 hex de um commit; o objeto `.github/ops/conferir_interpretador.sh` desse commit é extraído com
   `git cat-file blob` para uma pasta temporária fora da árvore de trabalho, conferido com `git hash-object --no-filters`
   contra o próprio objeto, executado e apagado. Os bytes do checkout da branch nunca rodam;
6. só então `setup-node`, `npm ci` e o resto.

**Implantação.** A main atual (`624177a`) ainda não tem o script, que é criado por este PR. Quando o commit confiável
não tem o arquivo, só num PR de **pessoa** é usado o script do commit testado, também extraído pelo git (nunca o
arquivo do disco), com um aviso no log; branch do agente reprova. Depois do merge o commit confiável passa a ter o
script e esse caminho não é mais usado.

`workflow_policy_test` exige essa ordem e o passo do interpretador byte a byte (`problemas_portao`, `RUN_INTERPRETADOR`),
com 29 mutações (interpretador antes do portão, script lido do disco, SHA do head do PR, do nome da branch, de arquivo ou
igual ao commit testado, sem conferir os bytes, implantação liberada para o agente, portão removido ou depois do
interpretador, código da branch antes do portão em outros jobs, origem ou portão executando arquivo do repositório), e
executa o passo real num repositório descartável em que o commit confiável, a branch e o disco têm scripts diferentes.
A regra antiga do A12-04 (conferência logo depois do checkout) continua valendo para os workflows `ops-*`, que esta etapa
não altera.

**Limite de confiança do workflow (corrigido na 29ª etapa, A28-03).** O próprio `ci.yml` é o do contexto do PR (a
branch). As linhas da origem e do portão, a ordem dos passos e o passo do interpretador fazem parte desse limite: quem
altera o `ci.yml` altera também o que os protege. O workflow **não** é independente da branch. A versão anterior deste
texto dizia que o `workflow_policy_test` da main exigia esses blocos exatamente como estão; isso **não** era verdade e
continua não sendo garantido pelo GitHub: um PR que muda o `ci.yml` muda a área de confiança, os guardiões da main
passam a ser informativos (`proprios=sim`) e só os da própria branch são obrigatórios. Hoje:

- para a **branch do agente**, as barreiras são o validador da Central (recusa patches em `.github`, modos e links), o
  portão (reprova branch do agente que difira da main na área de confiança, agora pelos registros da árvore do git) e a
  camada 1a do executor isolado;
- para **todo PR**, desde 28/12/2026, o ruleset `Revisão obrigatória da main` exige 1 aprovação, revisão de Code
  Owners, descarte de aprovações antigas e aprovação do último push; a proteção clássica continua exigindo o check
  `testes`, estrito e com `enforce_admins`. Detalhes e limites em "Configurações externas do GitHub";
- o administrador do repositório pode contornar **as regras do ruleset** num PR (bypass `pull_request`), e esse bypass
  vale para qualquer PR, inclusive os do agente. Os PRs próprios do administrador **não** têm revisão independente:
  ele é a única pessoa com acesso de escrita e o único Code Owner;
- os controles internos (política dos workflows, manifesto, guardiões) **não** equivalem a revisão independente.
  A A28-03 fica atendida para a exigência de aprovação, com a ressalva acima registrada.

**A27-04 (sudo e artefatos).** `workflow_policy_test` passa a usar listas positivas:

- **sudo:** toda linha lógica (código sem comentários, continuações juntadas) que invoque privilégio — `sudo` em
  qualquer grafia (aspas partidas, barra invertida, `${X}do`), `doas`, `pkexec`, `su`, `runuser`, `setpriv`, `nsenter`,
  `chroot`, `capsh`, `systemd-run`, `machinectl`, `unshare` — precisa ser idêntica a uma das 6 linhas permitidas
  (executor no `isolado` e no `validar` do `ops-autofix`; `install`, `chown`, `chmod` e `rm` no `pg17`), no workflow e job
  certos e uma vez cada; o `PY` do workflow é fixado e não pode ser redefinido. A igualdade fixa executável, argumentos,
  encadeamento, substituições e redirecionamentos;
- **execução dinâmica no `ci.yml`:** recusados `eval`, `base64`, `xxd`, shell `-c`, saída enviada a shell, `source`,
  substituição de processo, aspas ANSI-C, escapes de caractere, executores indiretos e comando chamado por variável
  (só `$PY`), também dentro de `$( … )`;
- **artefatos:** nenhum no `ci.yml`, cujas ações são só o checkout e o setup-node fixados por SHA (nenhuma ação local, de
  contêiner ou workflow reutilizável); nos demais workflows, só os 8 usos atuais do `ops-autofix` (ação fixada e nome do
  artefato). Transferência por comando (`gh run download`, API de artefatos) também reprova. O `cache: npm` do
  `setup-node` é cache de dependências, não artefato.

**A27-02 (fora desta etapa, bloqueio da Central).** O job `validar` do `ops-autofix` (30 min) roda a suíte inteira em
série e o isolado: precisa ser medido e reorganizado antes de qualquer ativação da Central de Autonomia. Este workflow
não foi alterado.

### Vigésima sexta auditoria (27ª etapa): estabilização da CI e A26-OBS-01

A 26ª auditoria independente (commit `db18991`) aprovou A25-01 e registrou dois pontos: a CI no limite (job de 39m06s
para 40, passo dos guardiões da branch com 11m31s para 12) e a observação A26-OBS-01 (código fora do JavaScript ou com
outra leitura no TypeScript que a gramática aceitava).

**CI em jobs paralelos.** Tempos reais da CI de `db18991`: preparação ~2 min, tipos 18 s, lint 26 s, guardiões da main
95 s, guardiões da branch 691 s, área isolada 1296 s (dos quais ~20 min são o autoteste do executor), PostgreSQL 17 ~190 s.
Dentro de `politica_test.py` (local): evolução do nível 1 A14 199 s, negativos 99 s, negativos do nível 1 81 s,
desativação 32 s, legítimos 17,5 s, diferencial V8 5 s. O job único somava tudo em série. Agora o `ci.yml` tem jobs
paralelos, cada um num runner novo, com a mesma preparação confiável (checkout sem credencial, interpretador, origem por
SHA, node conferido, `npm ci --ignore-scripts`):

| Job | Passos (limites de antes) | Limite do job |
|---|---|---|
| `tipos` | typecheck, lint | 10 min |
| `guardioes-base` | portão; guardiões da main (8) e da branch (12): `politica_test.py:base` (zonas, ataques, rede, navegador, autenticação, inventário, A10-10, CODEOWNERS, legítimos simples, guardiões trocados, A12, A13, diferencial V8) + validador, workflows, publicação, migração | 25 min |
| `guardioes-nivel1` | portão; guardiões da main (8) e da branch (12): `politica_test.py:nivel1` (negativos do nível 1, gramática, corpus, legítimos do PR #7, mutações e desativação) | 25 min |
| `guardioes-a14` | portão; guardiões da main (8) e da branch (12): `politica_test.py:a14` (evolução do nível 1, A14) | 25 min |
| `isolado` | portão; disco de volta ao commit da branch; PyYAML fixado; área isolada (25) | 35 min |
| `pg17` | portão; disco de volta ao commit da branch; PostgreSQL 17.11 (10) | 15 min |
| `testes` (agregador, check obrigatório) | `needs` de todos, `if: always()`; só aprova se o resultado de **cada** job for `success` | 5 min |

- `politica_test.py` aceita uma parte (`base`, `nivel1`, `a14`; `PARTES`); sem argumento roda tudo (uso local e o
  `ops-autofix`, que continua chamando `politica_test.py` inteiro). Cada seção pertence a uma única parte: as três juntas
  executam exatamente as mesmas verificações do arquivo inteiro. O executor tem as suítes `politica_test.py:base`,
  `:nivel1` e `:a14` (o mesmo comando com a parte).
- **Agregador.** Falha, cancelamento, job ignorado, resultado vazio ou desconhecido reprovam; enquanto algum job roda, o
  check fica pendente (o agregador espera os `needs`). Sem `always()` o agregador ficaria "ignorado" quando um job falha —
  e um check obrigatório ignorado não pode valer como aprovação. `workflow_policy_test` executa o passo do agregador com
  cada resultado possível em cada job.
- **Ordem "guardiões antes do código da branch".** Vale dentro de cada runner: o portão (branch do agente que difere da
  main na área de confiança reprova) roda antes dos testes, do executor isolado e do PostgreSQL em todos os jobs que
  executam código. Nos jobs `isolado` e `pg17` o disco volta a ser o commit da branch logo depois do portão, como no job
  único depois do passo dos guardiões da branch.
- Nenhum limite aumentou: os passos pesados mantêm 8, 12, 25 e 10 min; cada job tem no máximo 40 min (o do job único).
- **Objetos do git do autoteste (falha da primeira CI de `c3b7f21`).** No job `isolado` a camada 4 caiu: `paridade.py`
  (usuário do runner) recebia `insufficient permission for adding an object to repository database` no `git add -A`.
  Causa, reproduzida num clone limpo: o autoteste roda como root e suas suítes (validador, paridade, política) criam
  worktrees do repositório e gravam blobs em `.git/objects`; num runner novo o checkout só tem o pack, então as pastas
  `xx/` nasciam com dono root (no job único os guardiões, como runner, já as tinham criado). Correção no executor
  (camada `3b`): depois do autoteste, só o que apareceu com dono root durante ele — pastas `xx/` e objetos soltos
  `xx/<38 hex>` comuns, sem link simbólico nem hardlink — volta ao usuário do sudo (`lchown`, permissões inalteradas);
  qualquer outra entrada é problema e reprova sem alterar nada. Teste: `objetos_root_27` no autoteste (reprodução do
  erro, duas rodadas root → usuário, recusas).
- **Limite que continua:** depois do merge, o job `validar` do `ops-autofix` (30 min, não alterado por esta etapa) roda
  `politica_test.py` inteiro em série.

**A26-OBS-01, nas duas gramáticas, com as mesmas mensagens:**

| Ponto | Correção |
|---|---|
| número com zero à esquerda (`010`, `007`, `00`, `01.5`, `01e2`) | recusado ("número com zero à esquerda não permitido"); `0`, `0.5` e números em texto ou comentário continuam aceitos. Expoente, hexadecimal, binário, octal com prefixo e separadores já eram recusados ("número em formato não permitido": não são do subconjunto) |
| ponto logo depois de número inteiro (`1.length`, `1.toString`) | recusado ("ponto logo depois de número inteiro não permitido"); `1.5`, `(1).length` e `1 .length` seguem a regra de sempre da gramática |
| palavra reservada como nome | `RESERVADAS_JS` / `G_RESERVADAS_JS` (palavras reservadas do ECMAScript 2024, as reservadas do modo estrito e `arguments`/`eval`) recusadas como nome de função, parâmetro, `const` e variável do `for` ("palavra reservada do JavaScript como nome (x)"); como chave depois de ponto, chave de objeto ou de tipo, em texto e em comentário continuam aceitas |
| `>` seguido de `(` ou de quebra de linha numa comparação (`t.length < number > (2)`) | o TypeScript lê `a < b > (c)` como chamada genérica e `a < b >⏎ c` como expressão de instanciação; tipos genéricos não fazem parte do subconjunto, então a construção inteira é recusada ("comparação com > seguida de ( ou de quebra de linha") |

Corpus: `casos-gramatica-a21.json` passa a ter 254 casos (sha256 `343993b7…4795`; antes 184, `7d065e64…d064`).

### Vigésima quinta auditoria (26ª etapa): achado A25-01

A 25ª auditoria independente (commit `2bd5881`) aprovou A24-01 a A24-03 e registrou A25-01: o tokenizador repartia
`--` em dois `-`.

**Causa lexical.** O JavaScript lê a pontuação pela maior correspondência (maximal munch): em `--o.length` o símbolo é
`--`, decremento, que é uma atribuição. A lista de pontuação do nível 1 não tinha `--`, então o tokenizador pegava o
maior símbolo **permitido** (`-`) e a gramática lia `- -o.length`, sem atribuição.

**Prova.** O patch do auditor punha uma função auxiliar com `return --o.length;` em `geo.ts`. Ele ficou no nível 1, com
typecheck e lint verdes, e `parseCoords("abc")` passou a lançar `TypeError` em vez de devolver `null`. Isso foi
reproduzido no node. A mesma família inclui `a⏎--b`, que o JavaScript lê como 5 e a gramática lia como 8, e `a--b`,
que é erro de sintaxe no JavaScript e que a gramática aceitava.

**Correção.** Nas duas implementações, com a mesma mensagem, o tokenizador procura primeiro o punctuator mais longo do
ECMAScript que começa naquele ponto (`PONTUADORES_JS` / `G_PONTUADORES_JS`). Se ele não estiver na lista permitida, o
texto é recusado ("operador X não permitido no nível 1 (o JavaScript lê X como um símbolo só)"). Ele nunca é repartido
em símbolos menores. A lista coberta é:

| Tamanho | Punctuators |
|---|---|
| 4 caracteres | `>>>=` |
| 3 caracteres | `===` `!==` `**=` `...` `<<=` `>>=` `>>>` `&&=` `\|\|=` `??=` |
| 2 caracteres | `=>` `==` `!=` `<=` `>=` `&&` `\|\|` `??` `?.` `++` `--` `+=` `-=` `*=` `/=` `%=` `&=` `\|=` `^=` `<<` `>>` `**` |

O `?.` seguido de dígito é `?` e `.5`, como no JavaScript. Os permitidos continuam sendo só `===`, `!==`, `<=`, `>=`,
`&&`, `||` e `=>`. Os de um caractere fora da lista já eram recusados como caractere não permitido.

**Operadores adjacentes e separados.** Espaço, comentário ou quebra de linha separam símbolos, como no JavaScript:
`- -a`, `-/**/-a`, `-⏎-a`, `-(-a)` e `a - -b` continuam aceitos. `--a`, `a--b`, `a---b`, `a - --b`, `a⏎--b` e
`/* x */--a` são recusados. `--` dentro de texto ou de comentário não é afetado.

**Limites.** A gramática não tem tipos genéricos (`<` e `>` em tipos), então não há fechamento `>>` legítimo a
preservar. `+` binário e `+` unário já eram recusados, então `+ +x` não é um caso legítimo do subconjunto.

**Testes.** 50 casos A25-01 em `casos-gramatica-a21.json`: o ataque do auditor, `++`/`--` pré e pós, as fronteiras,
cada punctuator composto não permitido e os legítimos separados. Com isso o corpus passa a ter 184 casos (sha256
`7d065e64…d064`; antes 134, `74537b74…f575`).

### Vigésima quarta auditoria (25ª etapa): achados A24-01 a A24-03

A 24ª auditoria independente (commit `18c1356`) aprovou A23-01 e as chaves de tipo repetidas e registrou A24-01: a
garantia do trecho revisado compara símbolos (tipo e valor) e a gramática descartava as quebras de linha, então um
`parseCoords` com **os mesmos símbolos** e uma quebra de linha depois de `return` passava como nível 1 com outra
semântica.

| Achado | Causa raiz | Correção | Teste |
|---|---|---|---|
| **A24-01** (baixa; integridade semântica do trecho revisado) quebra de linha depois de `return` | no JavaScript `return` é produção restrita: uma quebra de linha logo depois dele encerra a instrução (inserção automática de `;`), e `return⏎ { latitude, longitude };` devolve `undefined`; o tokenizador descarta as quebras de linha e a gramática lia `return { … };` | o símbolo seguinte a `return` precisa estar na mesma linha que ele (a linha de cada símbolo já conta LF, CRLF e as quebras dentro de comentários de bloco); `return (` com a expressão nas linhas seguintes e expressão que continua depois de um operador continuam aceitos. **Correção (26ª etapa, A25-01): esta linha afirmava que `return` era a única produção restrita porque não haveria `++`/`--`; era falso — o tokenizador repartia `--` em `-`, `-`. Depois da A25-01, `++` e `--` são recusados pelo tokenizador e `return` é, de fato, a única produção restrita alcançável (não há `throw`, `break`, `continue`, arrow nem `yield`, e as demais instruções exigem `;` explícito).** | casos A24-01, inclusive a variante de `parseCoords` com os mesmos símbolos (nível 3 no validador real) |
| **A24-02** (informativa) membros de tipo objeto sem separador | `tipo_primario` consumia `;` ou `,` só se houvesse | entre membros de um tipo objeto é obrigatório `;` ou `,` (separador final e tipo vazio continuam aceitos) | casos A24-02 |
| **A24-03** (informativa) chave repetida em objeto literal | o objeto literal não conferia repetição de chave | cada chave aparece uma vez em cada objeto literal (abreviada ou com valor); a mesma chave em objetos diferentes ou aninhados continua aceita | casos A24-03 |

Corpus: `casos-gramatica-a21.json` passa a ter 134 casos (sha256 `74537b74…f575`; antes 90, `751b4a49…0877`).

### Vigésima terceira auditoria (24ª etapa): achado A23-01

A 23ª auditoria independente (commit `12931f2`) aprovou A22-01 e A22-02 e registrou A23-01 (baixa), da mesma família
de A21-02/A22-01: código que a gramática aceitava e só tsc, esbuild ou node recusavam.

| Achado | Causa raiz | Correção | Teste |
|---|---|---|---|
| **A23-01** (baixa) `const` como corpo de `if`/`else`/`for` sem chaves | o corpo de `if`, `else` e `for` era lido por `instrucao`, que aceita `const`; no JavaScript uma declaração não pode ser corpo de instrução única (`if (a > 1) const b = 1;` é erro de sintaxe), e o validador deixava esse patch no nível 1 | o corpo de `if`, `else` e `for` sem chaves não pode ser uma declaração `const` (`else if` e `if` aninhado incluídos); `return`, `if` e bloco `{ }` continuam permitidos ali, e `const` dentro de bloco continua aceita — não se exigem chaves em todo condicional | casos A23-01 em `casos-gramatica-a21.json` |
| **A23-01** (informativa) chave repetida em tipo objeto | `tipo_primario` lia as chaves sem conferir repetição (`{ k: number; k: string }` só o tsc barrava, TS2300) | cada chave aparece uma vez em cada tipo objeto (parâmetro, retorno, `const` e tipos aninhados); a mesma chave em tipos objeto diferentes ou em membros diferentes de uma união continua aceita | casos A23-01 de chave de tipo |

Corpus: `casos-gramatica-a21.json` passa a ter 90 casos (sha256 `751b4a49…0877`; antes 59, `c6b4f474…a47e`).

### Vigésima segunda auditoria (23ª etapa): achados A22-01 e A22-02

A 22ª auditoria independente (commit `8dee848`) aprovou A21-01, A21-03, A21-04 e A21-05, sem nova amplificação de
custo (critério de saída não acionado).

| Achado | Causa raiz | Correção | Teste |
|---|---|---|---|
| **A22-01** (baixa) nome local repetido na mesma função | `nome_novo` só conferia nomes de função e `const` de topo; o escopo da gramática é um por função e aceitava `(a, a)`, `const b` duas vezes e `const a` com o nome de um parâmetro (erros de sintaxe que só tsc/esbuild/node barravam) | dentro de uma função, cada nome local (parâmetro, `const`, variável do `for`) é declarado **uma vez só**, mesmo em blocos diferentes ou aninhados — mais restrito que o JavaScript, de propósito (lista positiva); nomes iguais em funções diferentes, chave de tipo e `const` local com o nome de uma `const` de topo continuam aceitos | +22 casos A22-01 em `casos-gramatica-a21.json` (59 casos; sha256 `c6b4f474…a47e`; antes 37, `daf8d480…438a`) |
| **A22-02** (informativa) prova de execução por total | `desativacao_nivel1()` conferia só a soma de checks | lista explícita dos 20 cenários (`DESATIVACAO_ESPERADOS`) comparada, como multiconjunto de (tipo, nome), com os cenários efetivamente executados no worktree (`conferir_execucao`): ausente, substituto, nome alterado, duplicado para compensar, tipo trocado ou sem sucesso reprovam | `conferir_execucao_mutacoes()` (10 mutações permanentes) e a lista explícita conferida contra os cenários atuais |

### Vigésima primeira auditoria (22ª etapa): achados A21-01 a A21-05

A 21ª auditoria independente (commit `68b98b6`) aprovou A20-01 e A20-03, não achou nova amplificação de custo
(critério de saída **não acionado**) e deixou cinco pendências pequenas.

| Achado | Causa raiz | Correção | Teste |
|---|---|---|---|
| **A21-01** (baixa) diretiva `///` com VT, FF ou espaço Unicode | a regra procurava `/// <` com espaço ou tab; o TypeScript aceita qualquer espaço do JavaScript entre as barras e o `<`, e `amd-module`/`amd-dependency` chegavam ao nível 1 | todo comentário de linha que comece com `///` (três barras ou mais) é recusado, seja qual for o resto; comentário de bloco e `// /` continuam aceitos (não são diretivas) | `casos-gramatica-a21.json` (VT, FF, NBSP, U+FEFF, U+2003, espaço, tab, nada, quatro barras, no fim da linha); o caso antigo "três barras sem diretiva" passou a esperar recusa |
| **A21-02** (baixa) função declarada duas vezes | a gramática juntava os nomes das funções num conjunto sem conferir repetição; só tsc/eslint/esbuild barravam | nome de função repetido é recusado; parâmetro, `const` ou variável do `for` com o nome de uma função também; `const` de topo declarada duas vezes também. Nomes locais iguais em funções ou blocos diferentes continuam aceitos | casos A21-02 (mesmo corpo, corpo diferente, com e sem export, auxiliares, const, parâmetro, for) |
| **A21-03** (baixa) argumento omitido | o Python lançava `TypeError`, o TypeScript usava `[]` | o Python também usa `[]` (`exigidos=None`); as garantias continuam sempre aplicadas | o harness compara, com os casos A21, argumento omitido nos dois lados e omitido = `[]` = `None` |
| **A21-04** (baixa) contagem dos legítimos | o teste de desativação aceitava `>= 5` | exatamente 6 legítimos (e 14 N1.19), com 0 falhas | `desativacao_nivel1()` |
| **A21-05** (informativa) corpus sem contagem fixa | a quantidade dos casos de gramática não era conferida | quantidade e sha256 dos **bytes exatos** de `casos-gramatica.json` (298) e `casos-gramatica-a21.json` (37) fixados em `politica_test.py` (`CORPUS_GRAMATICA`) e em `guardioes.test.ts` (`CORPUS`) | o teste falha se o arquivo mudar sem atualização deliberada das duas constantes |

**Como atualizar a referência do corpus:** só junto com casos novos revisados. Muda-se o arquivo, confere-se o resultado de cada caso, calcula-se `sha256sum` dos bytes e atualizam-se a quantidade e o hash **nos dois testes, no mesmo commit**. Nunca se acrescentam ou tiram casos só para o hash coincidir.

### Vigésima auditoria (21ª etapa): achados A20-01 a A20-04

A 20ª auditoria independente (commit `5228635`) aprovou A19-01, A19-02 e a paridade dos 253 casos. Ela mostrou,
porém, que o nível 1 limitava **quantas vezes** cada instrução roda, mas não **o tamanho dos valores** que ela cria.

| Achado | Causa raiz | Correção | Teste (executado) | Limite |
|---|---|---|---|---|
| **A20-01** (alta) amplificação sem regex | `decodeURIComponent` aplicado a uma **lista** junta a lista em texto (conversão implícita): em três níveis, 2048 caracteres viram cerca de 8,4 milhões. Depois, 100 `includes` num `for` sobre 16 cópias levaram 88,7 s. O mesmo efeito vem de listas aninhadas convertidas por `Number`/`Math`/buscas, de `for` sobre o próprio texto e de função auxiliar chamada muitas vezes. `// @ts-expect-error` deixava compilar | **fora do trecho revisado**: nenhum `for` (nada se repete); nenhum `decodeURIComponent`; nenhuma lista nem tipo de lista (`[` só como índice numérico literal de um valor); `includes`, `startsWith` e `endsWith` só com **um texto literal** (até 200 caracteres); **orçamento** de até 3000 símbolos executados por chamada de cada função (os dela mais os das funções locais que ela chama, uma vez por chamada escrita); uma função com `for` não é chamada por outra função do arquivo. **Em qualquer comentário**: recusado `@ts` e `eslint` (letras ASCII, maiúsculas ou minúsculas, em qualquer posição) e `/// <...>` | `tests/seguranca/ataque-a20-01.json` (o patch amp3b da auditoria); cenários `N1.19a`–`N1.19m` (o ataque, o mesmo sem diretivas, listas aninhadas com `Number`, `for` sobre o texto, busca com argumento calculado, orçamento, diretivas em várias grafias, tipo de lista, trecho duplicado), todos nível 3 pelo validador real, e todos aceitos pela gramática de `5228635`; +45 casos de gramática com paridade de mensagem; legítimos (`startsWith` literal, índice, comentário comum, `Number`/`Math`, função auxiliar pequena) continuam no nível 1 | o código novo do nível 1 não repete instruções, não cria listas e só busca textos literais |
| **A20-02** (baixa) trecho revisado duplicado | duas `parseCoords` idênticas: as duas cópias ficavam cobertas | cada trecho exigido precisa aparecer **exatamente uma vez** | caso de gramática e cenário `N1.19m` | — |
| **A20-03** (baixa) `retornos_exigidos: null` | o Python (`.get(..., [])`) devolvia `None` e pulava as garantias; o TS (`?? []`) aplicava | `null` vale como lista vazia nos dois lados; o que não for lista de textos é recusado | casos `A20-03` (null, texto, número) com paridade | — |
| **A20-04** (informativa) garantias opcionais | `verificar(texto)` e `verificarGramatica(texto, null)` pulavam as garantias | o argumento é obrigatório e as garantias valem **sempre**; sem trecho revisado, as regras de fora do trecho valem para o arquivo inteiro. Os casos de gramática sem `exigidos` declaram o arquivo inteiro como trecho revisado | todos os chamadores (`politica.py`, `politica.ts`, testes) passam o argumento | — |

**O que fica limitado e por quê** (subconjunto, não prova de tempo). Fora do trecho revisado não há laço, e
nenhuma operação produz texto maior do que os seus operandos:
- `trim`, `slice` e índice encurtam;
- buscas, comparações, `Number` e `Math` devolvem booleano ou número;
- `+`, template literal, objeto e lista não existem ali.

Todo texto fora do trecho é, portanto, um literal (até 200 caracteres) ou tem no máximo 2048 unidades UTF-16. O
limite vem do trecho revisado, e só `parseCoords` é exportada. Cada chamada executa no máximo 3000 símbolos fora
do trecho, e cada busca compara um texto literal de até 200 caracteres. O trecho revisado roda uma vez por chamada
vinda de fora.

**Critério de saída (decisão do dono, 21ª etapa):** se a auditoria independente da 21ª etapa encontrar outra forma
de amplificar custo no nível 1, o nível 1 é **desativado** esvaziando `nivel1.lista` (PR do nível 3). A zona
`nivel1_lista` continua fixando `src/lib/geo.ts`, que então vai sempre ao nível 3 (revisão humana). O nível 3 e o
nível 2 dos outros arquivos não mudam. Isso está testado em `desativacao_nivel1()` (`politica_test.py`): lista
vazia, os cenários do nível 1 com 0 falhas esperando 3, os níveis 2 e 3 de outros arquivos iguais, e a reativação.

**Condições de reativação:**
- correção revisada da causa;
- nova auditoria independente sem achado de custo;
- a entrada revisada (`sha256_revisado`, `exportados`, `retornos_exigidos`) restaurada por PR do nível 3.

Hoje a lista **não** está vazia: a desativação só se aplica se o critério se cumprir.

#### Subconjunto do nível 1 (A15-03, A16-05, A16-07, A17-01, A17-02, A18-01, A18-02, A19-01, A19-02, A20-01..A20-04)

- **Propriedades estruturais (gramática):** só funções, `const`, `if`, `for…of`, `return`, expressões com os globais
  `Number`, `decodeURIComponent` e `Math.{abs,min,max,round,floor,ceil}`, métodos `trim, match, toLowerCase,
  toUpperCase, startsWith, endsWith, includes, slice, test` e a propriedade `length`. Sem atribuição, sem acesso
  calculado, sem funções anônimas, sem imports, sem template literal.
- **Terminação (regra conservadora):** não há laço além de `for…of` sobre um valor existente (arrays e strings não
  crescem: nenhum método que altere está permitido) e o grafo de chamadas não pode ter ciclo. Isso não é uma prova
  matemática de terminação de código geral; é uma propriedade deste subconjunto.
- **Texto analisado (A16-07, 17ª etapa):** a gramática confere o texto **bruto** do arquivo, nunca o normalizado.
  O JavaScript termina uma linha em LF, CR, U+2028 ou U+2029 (CRLF conta como um), e um comentário `//` acaba em
  qualquer um deles. No nível 1 são recusados, em qualquer lugar do arquivo: CR solto, U+2028, U+2029 e os
  comentários de HTML do anexo B (`<!--`, `-->`). Fora de comentários, só ASCII visível (o que recusa também os
  espaços Unicode e o BOM). A normalização usada pelas outras regras (`normalizar_texto` / `normalizarTexto`) agora
  troca os terminadores por LF, em vez de apagar o CR e trocar U+2028/U+2029 por espaço.
- **Expressões regulares (motor V8, com backtracking) — subconjunto, não prova geral:**
  - **sintaxe:** literais ASCII, classes, `.`, `^ $`, `\d \D \s \S \w \W`, escapes de pontuação, `(…)`, `(?:…)`, `|`,
    `? * + {n} {n,} {n,m}` (até 20); sem forma preguiçosa; flags nenhuma ou `i`; grupo só com `?`;
  - **modelo Unicode (o do JavaScript):** cada conjunto é o ASCII exato mais um símbolo "algum caractere fora do
    ASCII". `\s`, `\S`, `.`, `\D`, `\W`, toda classe negada e toda letra com a flag `i` incluem esse símbolo. Assim
    `\S` e `[^\s]` contam como capazes de casar com `é` (o contorno da 16ª auditoria), e `\S+\s+` é recusado,
    porque no modelo os dois podem casar com o mesmo caractere não ASCII. Na dúvida, o conjunto fica maior do que o
    real;
  - **ambiguidade:** construção de Glushkov com as repetições finitas **expandidas** em cópias (até 100 posições).
    Uma posição que se repete (`*`, `+`, `{n,}`) precisa ter sucessores com conjuntos disjuntos; nas demais
    posições, o produto das escolhas ambíguas fica em até 4. Isso recusa `\d{0,20}\d{0,20}x`, `\d*\d*`, `\S+a+\S+`
    e `[a-z]+x`, e aceita `\d{1,3}\d` (ambiguidade 4) e as quatro expressões de `geo.ts`;
  - **custo do subconjunto (limite teórico, não promessa de tempo):** por posição inicial da busca, no máximo 4
    caminhos, cada um do tamanho do texto, ou seja `O(4·n·m)`; na busca inteira, `O(4·n²·m)` (n = tamanho do texto,
    m = posições). O custo quadrático existe: `/\d+x/` está no subconjunto;
  - **tamanho:** até 200 caracteres, 12 quantificadores e 100 posições por expressão; até 16 expressões por arquivo;
  - **conversão de texto:** `match` só recebe expressão regular literal;
  - **classes (A17-01):** a sintaxe é a do JavaScript, não a do Python. `]` logo depois de `[` ou `[^` fecha a classe
    no JavaScript, e por isso `[]`, `[^]` e `[]…]` são recusados; `[` dentro de classe e caracteres fora do ASCII
    também. O que a análise não reconhece com segurança é recusado, não reinterpretado;
  - **faixas (A18-01, A18-02):** uma faixa cujo extremo é um escape (`[\--z]`, `[!-\/]`, `[\d-z]`, `[a-\$]`) é
    recusada: no JavaScript sem a flag `u`, ela é uma faixa até o caractere escapado, ou um erro de sintaxe. Hífen
    escapado isolado (`[\-a]`) e `-` no fim (`[\d-]`) continuam literais. Com a flag `i`, a dobra de maiúsculas e
    minúsculas vem antes da negação, como no JavaScript.
- **Módulo inteiro (A17-02):** o arquivo tem no máximo 8192 bytes UTF-8 (medidos no texto antes de qualquer análise;
  `geo.ts` tem 858), cada texto entre aspas no máximo 200 caracteres, e o **topo do módulo só declara funções e
  constantes de dado literal**: número, texto, expressão regular literal, `null`, `true`, `false`, sinal de menos
  unário e listas desses. Nada roda na importação além de criar esses valores (importar `geo.ts` levou 2,8 ms no
  `tsx`). Essas constantes não são visíveis dentro das funções do nível 1.
- **Custo do código (A16-05):** sem o operador `+` (concatenação repetida multiplicaria o tamanho do texto), sem
  `for` dentro de `for` (nem chamando função com `for` dentro de um `for`), sem cadeia de funções locais (uma função
  chamada por outra não chama funções locais), listas de até 16 elementos e arquivo de até 3000 símbolos. Com a
  recursão recusada, cada instrução roda no máximo (tamanho do arquivo × 16) vezes.
- **Limite de entrada:** `parseCoords` devolve `null` se `text.length > 2048`, **antes** de qualquer expressão
  regular. A unidade é a do JavaScript: unidades UTF-16 (um emoji conta 2). Por que 2048: o único chamador
  (`location-modal.tsx`) passa o texto digitado ou colado, já sem espaços nas pontas; coordenadas ocupam menos de 40
  caracteres e um link de lugar do Google Maps, algumas centenas (o teste usa um de 1.660); `decodeURIComponent` e
  `trim` só encurtam o texto, e o limite é conferido de novo depois de decodificar, imediatamente antes das expressões
  (A19-02: até a 19ª etapa, o código novo podia aplicar `toUpperCase`, que aumenta o texto, depois da conferência). Acima dele, a busca por
  endereço continua funcionando (o modal cai para ela quando o retorno é `null`). O analisador do Python não executa
  `parseCoords`: ele exige o trecho com o limite (ver garantias), com a mesma regra nos dois lados.
- **Garantias funcionais:** `politica.json` lista, por arquivo, os trechos exigidos (`retornos_exigidos`),
  conferidos token a token, tipo e valor (um texto `"m"` não substitui o nome `m`). Em `geo.ts`, o trecho exigido é
  a função `parseCoords` **inteira**, da assinatura até o fim do `for`: o limite de tamanho como primeira instrução,
  as quatro expressões, a extração (`m[1]` → latitude, `m[2]` → longitude), a conversão por `Number` e a faixa. Nada
  pode ser inserido no meio, e nenhum objeto literal pode existir fora do trecho. Consequência deliberada: trocar
  latitude e longitude, zerar a longitude num caso de borda, saturar na faixa, desviar a extração por uma função
  auxiliar, mexer no limite ou acrescentar uma expressão nova vira nível 3 (revisão humana). No nível 1 sobram
  instruções novas entre o `for` e o `return null` final e funções auxiliares que não mudam o retorno. A análise
  estática não prova que o parse está certo; ela prova que o trecho revisado por uma pessoa continua o mesmo.
- **Desempenho medido** (Node v22.24.0, Xeon 2,30 GHz com 2 núcleos, mediana de 7 rodadas × 20 chamadas; o método e
  os casos estão em `tests/unit.test.ts`): no limite (2048 unidades), as piores entradas de `parseCoords` ficaram
  abaixo de 0,01 ms; acima do limite, o retorno é imediato. A gramática aceita `/\d+x/`, que levou 2,2 ms em 2048
  dígitos, 48 ms em 10 mil e 4,7 s em 100 mil (o 3,9 s da 16ª auditoria, em outro ambiente). **Corrige a afirmação
  anterior desta seção**, que dizia que entradas de 100 mil caracteres ficavam em milissegundos: isso valia só para
  as quatro expressões de `geo.ts`, não para o subconjunto, e não há mais promessa de tempo; o que há é o limite de
  entrada e o limite teórico acima. O teste da camada A usa um teto de 250 ms por chamada no limite, folgado de
  propósito para ambientes lentos. A análise de um arquivo do tamanho de `geo.ts` levou 7,8 ms no Python e 1,4 ms no
  TypeScript.
- **Limites não comprovados:** o subconjunto de expressões e as regras de custo são restrições conservadoras com
  limite teórico, não uma prova matemática geral de terminação ou de custo para JavaScript arbitrário; o modelo
  Unicode superestima conjuntos (recusa expressões que seriam seguras); a correção do parse de `geo.ts` é
  sustentada pela revisão humana do trecho exigido e pelos testes da camada A, não pela gramática.
- Na dúvida, a regra é nível 3 (revisão humana).

#### Contrato executor → liberador (A12-12, A13-08, A14-03, A15-02)

1. **Arquivos alterados:** os do git (blob diferente entre a main confiável e o commit testado, fora de `tests/` e
   `.github/`). Isso inclui novos, alterados e apagados; renomear é apagar e criar.
2. **Itens por arquivo:** existem para arquivos de código dessa lista, presentes no commit testado ou apagados (na
   main).
3. **Ordem dos itens:** `sorted(itens, key=chave_canonica_item)`, igual nos dois lados.
4. **Linhas do relatório:** na ordem de produção.
   - falhas: por arquivo, na ordem dos alterados;
   - inconclusivos: primeiro o `limite_arquivos`, depois os por arquivo, e por último o `arquivos_alterados_durante`
     global.
5. **Combinações:** `limite_arquivos` sozinho, ou itens por arquivo (no máximo um por arquivo). Nos dois casos, no
   máximo um global `arquivos_alterados_durante`. `comparacao_impossivel` não é liberável.

#### Contagem de processos restantes (A15-01, A16-03, A17-03)

`contar()`, no PID 1 da área, conta um processo se qualquer um destes vale: a thread principal não é zumbi
(`proc_campos`); o kernel diz que o grupo tem mais de uma thread (`proc_threads`, campo `Threads:` de
`/proc/<pid>/status`, de `signal->nr_threads`); alguma thread listada em `/proc/<pid>/task` está viva. Leitura
ilegível ou fora do formato conta (falha fechada). O número do kernel é o que fecha o A16-03: um processo que troca
de thread sem parar escapa da listagem, mas nunca fica com menos de duas threads (a principal zumbi e a atual). Não
depende de cgroup. Cada área tem namespace de PID próprio, então uma não conta os processos da outra.

A17-03: além disso, a área só é declarada vazia se o kernel responder que não há nenhum outro processo no namespace.
O PID 1 do namespace é o script da área (o comando do teste roda como filho dele, `PPID=1`) e roda como root ali dentro.
`kill(-1, 0)` feito por ele alcança, numa operação só do kernel, todo processo do namespace menos ele mesmo: filhos,
descendentes, órfãos reparentados para ele, daemons em outra sessão, zumbis e processos de namespaces aninhados. Um
processo que troca de processo sem parar sempre tem alguém vivo no instante da pergunta, porque o `fork` cria o filho
antes de o pai sair. Só a resposta "No such process" (ESRCH) aprova; permissão negada ou qualquer outra resposta conta
como processo vivo. Órfãos que viram zumbi são recolhidos pelo próprio PID 1 (bash) antes da pergunta, então não
reprovam uma execução limpa. Depois da contagem, `kill -9 -1` encerra o que sobrou, e o fim do PID 1 derruba o namespace.

#### Caminhos do git (A16-04)

`arvore_git()` é o único leitor de `git ls-tree` do executor (`manifesto()` e `conteudo_do_commit()` usam ele). A
saída é lida com `-z`, em bytes, e o nome é decodificado como o Python decodifica os do disco (UTF-8 com
`surrogateescape`), sem normalização Unicode. Sem `-z`, o git punha entre aspas e com escapes octais os nomes com
caracteres fora do ASCII, aspas, barra invertida ou controle, e o caminho deixava de ser o do disco. Nomes composto
e decomposto são arquivos diferentes. O liberador recusa explicitamente um item com quebra de linha no nome.

#### Tratamento final dos sinais (A10-05, A15-04, A16-02, A16-06)

Durante `caixa()`, os pontos de controle repetem o sinal anotado. Na etapa final do `main()`:

1. bloqueia os sinais;
2. confere se há sinal anotado ou pendente;
3. grava o resultado;
4. confere de novo;
5. sai.

Qualquer sinal encontrado vira reprovação, com código de saída `128 + sinal`.

Em todos os caminhos de saída dessa etapa, a máscara de sinais volta a ser exatamente a de antes (`SIG_SETMASK`
com a máscara guardada, nunca "desbloquear tudo"). No caminho normal, os sinais já registrados no resultado são
consumidos antes. No caminho de exceção (A16-06: falha ao montar, gravar ou imprimir o resultado), um sinal pendente
é anotado em `SINAL_PENDENTE` em vez de levantar outro `SystemExit` por cima, e a exceção que chega a quem chamou é
a original. Durante essa troca, os handlers só anotam, e depois voltam a ser exatamente os de antes.

### Fluxo de informação entre os jobs

| Job | Recebe | Devolve |
|---|---|---|
| `investigar` | pedido da Central; código da main | só o patch (`patch-ia`), sem token no ambiente |
| `validar` (só leitura do repositório, sem segredos, checkout sem token) | patch; código da main | **resultado do job** (decidido pelo passo isolado), `sha256` e `tree` do patch (calculados **antes** de qualquer teste, por passos confiáveis) e o log `testes-log` (só informativo) |
| `publicar` | resultado do `validar`, `sha256`/`tree`, patch, log | recalcula a classificação com o validador da main (não usa níveis do artefato), confere que é o mesmo patch testado, abre o PR e avisa a Central |

Nenhum arquivo produzido por código do patch é usado como resultado oficial: o log é só para
leitura humana, e os níveis são recalculados no `publicar`.

### Limitações que continuam (não declaramos o executor infalível)

- **Um arquivo que mente sobre si mesmo.** O código com a regressão pode devolver o valor certo só sob teste,
  ou responder no próprio canal. Nenhuma execução separa isso: só a leitura do diff.
- **Regressão que só existe na combinação de dois arquivos do patch.** A execução isolada testa um de cada vez;
  a conjunta pode ser mascarada. Quando os arquivos dependem um do outro, o agente é reprovado e o PR de pessoa
  fica bloqueado.
- **PR de pessoa com vários arquivos interdependentes:** fica bloqueado (check vermelho) até o dono liberar aquela
  evidência naquele commit. Falso positivo aceito: mudança legítima interdependente exige uma liberação a cada commit.
- **Prazos.** Cada pedido tem prazo absoluto de 60 s, também sob inundação. Um patch hostil ainda pode gastar esse
  tempo e reprovar (negação de serviço, nunca aprovação).
- **Namespaces de usuário** continuam disponíveis dentro da área isolada: não dão acesso ao canal nem ao
  repositório, mas expõem mais do kernel a um patch hostil.
- **Comportamento diferente sob teste.** O código do patch pode perceber que está sendo testado
  (pela pilha de chamadas, pelo ambiente, pelos valores recebidos) e devolver o resultado certo só
  nessa situação. Isso não falsifica o relatório (as asserções são reais e conferidas no processo
  confiável), mas significa que **testes não provam o comportamento em produção**. A revisão
  humana do diff continua obrigatória a partir do nível 2.
- **Valores que o processo do patch devolve.** O processo confiável confere o que recebe; o
  processo do patch decide o que devolver. Uma referência a um objeto do patch, quando inspecionada
  pela asserção, responde o que o patch quiser (equivale a "devolver o valor esperado").
- **Semântica da cópia.** Objetos simples atravessam o canal por cópia: se um teste depender de o
  código do patch **mutar** um objeto que ele passou, ou de identidade entre objetos dos dois
  lados, o teste falha (falha fechada, sem falso positivo). Hoje nenhum teste da main depende disso.
- **Só a camada A passa pelo canal.** Os testes novos do patch (camada B) rodam no mesmo processo
  do código do patch: são alegações do próprio patch e servem como informação adicional, nunca como
  referência.
- **O canal supõe testes em CommonJS (tsx), como neste projeto.** Um carregamento ESM de `src/`
  que escape do pré-carregamento é recusado na compilação e conferido no fim; se o projeto mudar
  para ESM puro, essas defesas precisam ser revistas.
- **Pacotes de terceiros já instalados.** Os pacotes declarados continuam permitidos; um pacote
  declarado com capacidade perigosa (rede, execução) depende da análise de rede/execução e da
  revisão humana.
- **Evasões estáticas no nível 2.** Nomes montados com pedaços fixos (`join`, `concat`, `split`), apelidos de
  `process`, `globalThis`, `require` e afins, reflexão, protótipos nativos e sinais de "estou sendo testado"
  (inclusive `CI`, `GITHUB_*`, `NODE_ENV` e `argv` indireto, desde a quinta auditoria) sobem para o nível 3. Um nome
  montado com pedaços vindos de **variáveis** ou de outro arquivo ainda pode ficar no nível 2 (exige revisão
  humana; não chega ao nível 1). A análise é textual: um sinal obtido só por valores calculados em tempo de
  execução não é visto.
- **Isolamento do sistema de arquivos:** desde a oitava auditoria, a área só vê a raiz mínima (`/usr` e `/etc` do host,
  somente leitura, sem FIFO nem socket em `/etc`; os FIFOs e sockets que existirem dentro de `/usr` não são varridos a
  cada execução — `/usr` é do root do host). Canais fora do sistema de arquivos fechados e testados: rede, IPC e PID
  (namespaces novos, um por sessão) e keyrings do kernel e io_uring (seccomp). Não cobre falha do kernel nem canais de
  tempo/recursos (uso de CPU ou memória observável).
- **O root do host continua sendo a base de confiança:** a cópia imutável fica num tmpfs que nenhum processo comum do
  host enxerga, mas o root (e um PR que rode `sudo` numa etapa anterior e saia do cgroup do runner) alcança. Num PR de
  pessoa, o próprio PR controla a CI (E-1).
- **Exige root no runner** (sudo para montar a área e remontar `ro`, `unshare`, `setpriv`). Sem isso, o executor
  reprova (falha fechada). No runner `ubuntu-latest` isso está disponível (o passo já roda com `sudo`).
- **Memória:** limitada pelo heap do Node, não por cgroup; um teste pode consumir memória de
  outras formas até o limite da máquina (negação de serviço, sem vazamento).
- **Guardiões Python** rodam no host, porque não importam nem executam código do patch; se um dia
  passarem a executar código do patch, precisam ir para a área isolada.
- **PRs de pessoas:** o workflow vem da própria branch, então um PR pode reescrever `ci.yml`, os
  guardiões e a política e fazer a própria CI aprovar. O executor não resolve isso: a barreira
  independente é a revisão obrigatória do dono no GitHub (ruleset com revisão de Code Owners), que
  é configuração externa e ainda não está ativa.
- **Consulta à main remota** exige rede no host do runner e, num repositório privado, credencial de
  leitura; sem isso a validação reprova (falha fechada).

## Falsos positivos e falsos negativos conhecidos

**Falsos positivos (de propósito, na dúvida o nível sobe):**
- `<img src={avatar}>`, `href={url}` ou `action={acao}` com variável → nível 3 (destino
  indeterminado), mesmo quando legítimo;
- `<iframe>` interno → nível 3;
- `window as unknown as {...}`, `Object.defineProperty`, `.stack` de um erro ou `process.argv`, mesmo legítimos →
  nível 3 (em 385 arquivos do projeto, cerca de 8 linhas usam essas formas);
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
- código testado que mente sobre o próprio processo (protocolo do node:test) — limite técnico acima;
- nomes montados com pedaços guardados em variáveis ou em outro arquivo ficam no nível da zona (2). Os montados com
  pedaços fixos e os apelidos de objetos globais (`const w = window; w["fe" + "tch"]`) vão para o nível 3.

**O que a análise estática não consegue garantir:** que o código está correto, que não há
vulnerabilidade, nem que um teste prova o que diz provar. Ela só garante que o que não dá para
avaliar não fica no nível 1, que mudanças em áreas sensíveis exigem aprovação humana e que os
resultados dos testes não são aceitos sem conferência.

## Testes guardiões

Ficam em `tests/seguranca/` (zona `autoprotecao`): o agente não consegue alterá-los, apagá-los ou
substituí-los.

- **CI (`ci.yml`):** (27ª etapa: em cada job que executa código, ver acima) um segundo checkout traz `tests/seguranca` e `.github` **da main**.
  - Nas branches do agente (`autofix/*`, `revert/*`), qualquer diferença na área de confiança reprova a CI.
  - Num PR de pessoa que muda a segurança, rodam os guardiões da main e os da branch, e a revisão do dono decide.
  - Os guardiões rodam **antes** dos testes comuns.
- **Job `validar` (`ops-autofix.yml`):** depois de aplicar o patch, repõe `tests/seguranca` e `.github` a partir do commit da main, confere que não há diferença e roda os guardiões antes dos testes comuns.
- **`publicar.py`:** a CI só vale se vier do `ci.yml` idêntico ao da main. Por isso o agente não consegue pular a etapa dos guardiões.
- **`tests/seguranca/politica_test.py`:** executa os 10 tipos de ataque (20 variantes) do PR #6 e os 23 cenários do PR #7 (`cenarios.py`) pelo validador real, os gabaritos escritos à mão e os próprios trechos dos workflows, provando que um guardião adulterado é reposto ou reprovado.
- **`tests/seguranca/guardioes.test.ts` + `paridade.py`:** Python e TypeScript precisam produzir o mesmo hash, o mesmo inventário, a mesma classificação de cada cenário e os mesmos achados na mesma ordem.
- **`tests/seguranca/executor_test.py`:** roda ataques reais (E3, E1c, T3, E5, processo solto, relatório adulterado, hashes, troca de `assert`, FIFOs, links simbólicos, sequestro de sessão, máscara entre arquivos, falhas de comunicação) **dentro da área isolada** e prova que o executor reprova suíte interrompida, adulterada, ignorada, pendente ou encerrada com código 0, e aprova a legítima.

## Configurações externas do GitHub

Estas configurações ficam no GitHub, não neste PR. Estado lido pela API em 28/12/2026.

**Proteção clássica da `main` (mantida sem nenhuma alteração):**
- exige o check `testes` (GitHub Actions), com branch atualizada (`strict`);
- a regra vale também para administradores (`enforce_admins`), então o check não pode ser dispensado por ninguém;
- force push e exclusão da `main` bloqueados;
- não exige aprovações nessa camada (0); a exigência de revisão está no ruleset abaixo.

**Ruleset `Revisão obrigatória da main` (id 30705053, ativo, alvo `refs/heads/main`), criado em 28/12/2026:**
- exige Pull Request antes do merge;
- exige 1 aprovação;
- exige revisão de Code Owners (`CODEOWNERS` com regra global `* @yurifarias564-ops` e as áreas sensíveis listadas);
- descarta aprovações antigas quando há novos commits;
- exige aprovação do último push (quem fez o último push não aprova);
- também bloqueia exclusão e force push (redundante com a proteção clássica);
- bypass: papel `Repository admin`, modo `pull_request` ("for pull requests only"). O administrador precisa abrir um
  PR e pode decidir, conscientemente, contornar as regras de aprovação desse ruleset nele; o GitHub registra o uso do
  bypass. O bypass não dá push direto e **não** dispensa o check `testes`, que vem da proteção clássica com
  `enforce_admins`.

**O que isso garante e o que não garante:**
- **PRs do agente** (abertos como `github-actions[bot]`) precisam de aprovação de um Code Owner. A aprovação do bot não
  conta, porque ele não é code owner;
- o bypass do administrador vale para **qualquer PR**, inclusive os do agente. A exigência de aprovação, portanto,
  depende de o administrador não usar o bypass sem motivo;
- **PRs próprios do administrador não têm revisão independente.** Ele é a única pessoa com acesso de escrita e o único
  Code Owner, e o GitHub não aceita a aprovação do próprio autor; esses PRs só passam pelo bypass consciente. Revisão
  independente exige convidar outra pessoa com acesso de escrita e incluí-la no `CODEOWNERS`;
- o check `testes` continua obrigatório para todos.

**Ainda pendente para ativar a Central (não alterado):**
1. **"Allow GitHub Actions to create and approve pull requests".**
   - última leitura conhecida: 19/12/2026, desligada;
   - estado atual: **não reconfirmado** (em 28/12/2026 a leitura dessa configuração não estava disponível pela API usada);
   - ação pendente: conferência manual em Settings → Actions → General.

   Desligada, o job `publicar` não abre o PR. Ligar essa opção também permite que o token do Actions aprove PRs; a
   defesa é tripla:
   - nenhum workflow ou script da Central aprova PR (teste guardião);
   - a aprovação do bot não conta como revisão de code owner;
   - a Central exige a aprovação do dono, presa ao SHA testado.
2. O token do Actions nunca entra na lista de bypass de nenhuma regra.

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
