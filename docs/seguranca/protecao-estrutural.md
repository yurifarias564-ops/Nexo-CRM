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
- **sem rede nenhuma** (namespace de rede vazio, sem interfaces);
- **usuário sem privilégio** (`nobody`, `setpriv` com `no_new_privs`, sem capacidades);
- **repositório, testes e node somente leitura** (bind mount `ro`); `/home`, `/root`, `/tmp`,
  `/var/tmp`, `/run`, `/mnt`, `/media`, `/srv`, `/var/lib/docker`, `/var/lib/containerd` e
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

### Fluxo de informação entre os jobs

| Job | Recebe | Devolve |
|---|---|---|
| `investigar` | pedido da Central; código da main | só o patch (`patch-ia`), sem token no ambiente |
| `validar` (só leitura do repositório, sem segredos, checkout sem token) | patch; código da main | **resultado do job** (decidido pelo passo isolado), `sha256` e `tree` do patch (calculados **antes** de qualquer teste, por passos confiáveis) e o log `testes-log` (só informativo) |
| `publicar` | resultado do `validar`, `sha256`/`tree`, patch, log | recalcula a classificação com o validador da main (não usa níveis do artefato), confere que é o mesmo patch testado, abre o PR e avisa a Central |

Nenhum arquivo produzido por código do patch é usado como resultado oficial: o log é só para
leitura humana, e os níveis são recalculados no `publicar`.

### Limitações que continuam (não declaramos o executor infalível)

- **Mentira sobre o próprio processo.** O código testado roda no mesmo processo do teste que o
  importa e pode reescrever o que o node:test envia ao processo pai (protocolo interno), por
  exemplo transformando a própria falha em aprovação. A área isolada impede que ele altere outros
  testes, o relatório oficial, arquivos do runner ou o resultado de outras execuções, mas não
  impede que ele minta sobre a execução em que está. Mitigações: os testes confiáveis rodam em
  execução separada dos testes do patch; o validador leva ao nível 3 os meios conhecidos
  (`process[...]`, `getBuiltinModule`, `process.stdout.write`, `child_process`, `node:fs`...); a
  aprovação humana continua obrigatória. Um apelido (`const p = process; p["get" + "BuiltinModule"]`)
  ainda escapa da análise estática.
- **Injeção na saída do node:test enquanto ele está vivo.** Um descendente pode escrever linhas na
  saída do processo pai (mesmo usuário dentro da área). A conferência estrita reprova resumos
  duplicados, conteúdo depois do resumo e numeração inconsistente; uma injeção que reproduza
  exatamente um relatório coerente e substitua o real não foi conseguida nos experimentos, mas não
  está provada impossível.
- **Exige root no runner** (sudo para montar a área). Sem isso, o executor reprova (falha fechada).
- **Memória:** limitada pelo heap do Node, não por cgroup; um teste pode consumir memória de
  outras formas até o limite da máquina (negação de serviço, sem vazamento).
- **Guardiões Python** rodam no host, porque não importam nem executam código do patch; se um dia
  passarem a executar código do patch, precisam ir para a área isolada.
- **PRs de pessoas:** na CI, a referência confiável é a própria branch (revisada pelo dono); só nas
  branches do agente a referência é a main.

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
- código testado que mente sobre o próprio processo (protocolo do node:test) — limite técnico acima;
- destinos e checagens escondidos por apelido (`const w = window; w["fe" + "tch"]`) ficam no nível da zona (2), não no 3.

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
- **`tests/seguranca/executor_test.py`:** roda ataques reais (E3, E1c, T3, E5, processo solto, relatório adulterado, hashes) **dentro da área isolada** e prova que o executor reprova suíte interrompida, adulterada, ignorada, pendente ou encerrada com código 0, e aprova a legítima.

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
