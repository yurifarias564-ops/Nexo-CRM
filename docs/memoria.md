# Memória persistente do Nexo — fase 1

Primeira camada da inteligência autônoma: registrar, organizar, recuperar e reutilizar o que foi aprendido.
É um **serviço compartilhado**, não uma parte do CRM: qualquer sistema, agente ou integração usa as mesmas
tabelas e o mesmo módulo (`src/lib/memoria`).

**Estado:** implementado e testado localmente. A migration `20261228000000_memoria.sql` está **pendente de
aplicação** (registrada em `supabase/historico-producao.json`); nada foi aplicado na produção. Não há tela nem
rota de API ainda.

## Dois núcleos separados

| Núcleo | Tabelas | O que guarda |
|---|---|---|
| Memória corretiva | `memoria_correcoes`, `memoria_ocorrencias`, `memoria_evidencias` | problema, sistema/componente, sintomas, contexto, assinatura do erro, causa-raiz, solução, arquivos/integrações, versão/commit, testes, resultado, limitações, quando reutilizar e quando não, evidências, estado |
| Memória de evolução | `memoria_evolucao` | ideias, funcionalidades, decisões arquiteturais e de produto, requisitos, melhorias, limitações, objetivos comerciais, roadmap, integrações; decisões aprovadas ou rejeitadas |

Comuns aos dois: `memoria_vinculos` (causa, incidente, solução, decisão; sempre na mesma empresa) e
`memoria_historico` (toda criação, alteração e mudança de estado, com ator, papel, campos alterados e valores anteriores).

Não existe tabela que misture os dois núcleos, e a busca corretiva nunca devolve itens de evolução.

## Escopo e isolamento entre empresas

- **`organizacao`**: memória de uma empresa (`organization_id` obrigatório). RLS pelos helpers que o resto do
  banco já usa (`private.can_access`, `private.has_role`).
- **`plataforma`**: memória do próprio Nexo (`organization_id` nulo). Pelo RLS, só a **conta da casa** (o dono da
  plataforma: `private.house_accounts`, o mesmo mecanismo de `public.is_house()`) lê e grava. O servidor
  (service role) também alcança, mas passa pelos mesmos gatilhos e não decide (ver "Autorização").
- A busca (`memoria_buscar`) exige o escopo e a empresa explicitamente e filtra por eles, além do RLS. Quem é
  membro de duas empresas só recebe a empresa pedida. O módulo TypeScript ainda descarta qualquer linha de outra
  empresa (terceira barreira).
- Vínculos, evidências e ocorrências só apontam para registros da mesma empresa (chave composta e gatilhos).
- A mesma assinatura em outra empresa é outro registro: nada é reaproveitado entre clientes.

## Estados e regra de validação

Correção: `proposta → em_investigacao → corrigida → validada → substituida`, além de `rejeitada`. As transições
são conferidas no banco; uma correção **nunca nasce validada**.

Para passar a `validada`, o banco exige:
1. evidência **aprovada** de teste (`teste_automatizado`, `ci` ou `monitoramento_producao`) **da versão atual do conteúdo**;
2. **e** evidência aprovada de `revisao_humana` ou `auditoria_independente` **da versão atual**;
3. nenhuma evidência reprovada dessa versão depois da última aprovação;
4. quem valida é um **usuário autenticado** dono ou administrador da empresa (na plataforma, a conta da casa).

`sugestao_ia` e `registro_manual` ficam registrados, mas nunca validam. Se aparecer uma reprovação da versão
validada depois da validação, a busca passa a mostrar a correção como **contestada**, e ela deixa de ser
apresentada como comprovada.

### Versão do conteúdo

Cada correção tem `versao_conteudo`, que **só o gatilho** define. Ela começa em 1 e sobe a cada alteração
substantiva: problema, sintomas, contexto, assinatura, causa, solução, artefatos, versões, testes, resultado,
limitações, condições, exclusões e critérios de reutilização. Mudança de estado, datas e metadados não mudam a
versão. O campo `revisao` continua existindo e conta qualquer alteração do registro.

Toda evidência recebe do banco a versão do conteúdo do momento do registro. O valor enviado pelo cliente é
ignorado, e a correção fica travada (`for share`) até o fim da transação, para a versão não mudar no meio. Só as
evidências da versão atual comprovam ou contestam. As antigas continuam no histórico, marcadas como de versão
anterior na busca (`vigente: false`) e no Markdown. Alterar o conteúdo e validar no mesmo comando é recusado.

### Autorização (decidido no banco)

| Ação | Quem pode |
|---|---|
| Validar correção; aprovar ou rejeitar item de evolução | usuário autenticado dono ou administrador da empresa; na plataforma, a conta da casa |
| `revisao_humana`, `auditoria_independente` | o mesmo, **e** que não seja o autor da última alteração do conteúdo |
| `teste_automatizado`, `ci`, `monitoramento_producao` | só o servidor (`service_role`, sem usuário), com `referencia` obrigatória |
| `registro_manual`, `sugestao_ia` | qualquer um com acesso (nunca validam) |

- Sem `auth.uid()` a resposta é sempre não: o servidor nunca valida, aprova, rejeita nem registra revisão. Antes,
  a checagem de papel era pulada quando não havia usuário.
- Quem registrou (`registrado_por`), a versão (`versao_conteudo`) e por onde entrou (`origem_registro`: `usuario` ou
  `servidor`) são definidos pelo gatilho. A empresa precisa ser a da correção.
- O histórico registra o papel da sessão (`authenticated`, `service_role`), e não o dono da função.

Uma correção validada, rejeitada ou substituída não tem o conteúdo alterado: a mudança vira uma correção nova,
que substitui a anterior. Evidências e histórico são somente acréscimo; correções, ocorrências e itens de evolução
não se apagam (o fim é pelos estados). Só a exclusão da empresa inteira leva a memória dela junto.

## Conteúdo proibido e conteúdo suspeito

- **Recusado no banco** (e antes, no TypeScript, com mensagem clara): token JWT, chave privada, chaves de API
  (OpenAI/Anthropic/Stripe/Asaas/AWS), tokens do GitHub e do Slack, credencial em URL, `Bearer`, senha ou segredo
  atribuído, CPF, CNPJ, e-mail e telefone. O banco recusa em vez de "limpar", para não alterar a evidência.
- **Sinalizado, nunca obedecido**: texto que pede para ignorar instruções, que tenta mudar o papel de quem lê, que
  manda executar comando, comando destrutivo, `curl | sh` e pedido de credencial. A memória recuperada vem com
  `instrucao: false` e uma lista de `alertas`. `comoDadoParaAgente()` entrega o registro a um agente como bloco
  de dado, sem que o conteúdo possa fechar esse bloco.
- Nenhuma coluna guarda um comando a executar.

## Recuperação (determinística)

`memoria_buscar(escopo, empresa, sistema, componente, tipo_problema, assinatura, texto, versao, contexto, ...)`:
- **assinatura normalizada** (minúsculas, sem números, uuids e hex longos) e busca textual `simple` do PostgreSQL;
- **versão**: `versao_min`/`versao_max` comparadas por partes numéricas (`2.10 > 2.9`);
- **condições**: o contexto de quem busca precisa conter `condicoes` e não pode conter nenhum item de `exclusoes`
  (ex.: `{"provedor": "zapi"}`; exclusão `{"plano": "gratis"}`);
- por padrão devolve só correções **comprovadas** e **aplicáveis**. Sem versão ou contexto na busca, a
  aplicabilidade fica `indeterminada` e vem sinalizada;
- cada resultado informa o que aconteceu, a causa, a correção, os testes, as evidências, quando reutilizar e
  quando não, a origem e o estado de validação.

Sem serviço pago e sem embeddings. A interface `MotorDeRecuperacao` permite acrescentar um motor semântico depois,
sem mudar quem consome.

## Markdown (visualização humana)

`exportarMarkdown()` gera `Memory/{Corrections,Incidents,Architecture,Decisions,Evolution,Roadmap,Integrations}/`
e `Memory/README.md`:
- um arquivo por registro (`C-<id>.md`, `I-<id>.md`, `E-<id>.md`);
- frontmatter com id, origem, estado e validação;
- links `[[...]]` entre causas, incidentes, soluções e decisões;
- saída determinística (mesma memória, mesmos bytes);
- texto registrado neutralizado (sem HTML, links falsos ou títulos injetados);
- recusa misturar empresas.

O PostgreSQL é a fonte oficial. A nota da correção mostra a versão do conteúdo e marca as evidências de versão
anterior. **Ainda não há integração com o Obsidian**: só a exportação, que devolve o conteúdo
e não grava em lugar nenhum. A sincronização (pasta, nuvem ou repositório) fica para uma fase com destino e
credenciais autorizados. Nada depende do computador do usuário.

## Uso pelo código

```ts
import { ServicoMemoria } from "@/lib/memoria";

const memoria = new ServicoMemoria(supabaseDoUsuario); // RLS vale
const alvo = { escopo: "organizacao", organizationId } as const;
await memoria.registrarOcorrencia(alvo, { sistema: "whatsapp", componente: "envio", tipoProblema: "falha_integracao",
  titulo: "Envio falhou com 401", assinaturaErro: mensagemDoErro, origem: "sistema" });
const comprovadas = await memoria.buscar(alvo, { sistema: "whatsapp", assinatura: mensagemDoErro, versao, contexto });
```

O cliente do servidor (`supabaseAdmin()`) só para o escopo `plataforma`, ou depois de validar o acesso à empresa.

## Relação com `ops_solutions` (Central de Autonomia)

`ops_solutions` continua como está: é a memória de trabalho da Central, só da plataforma, sem empresa, sem
histórico e sem evidência separada. A memória nova não a substitui nem a altera. Ligar as duas (por exemplo,
importar soluções da Central como `origem = importacao`) é um passo futuro.

## Testes

`npm run test:memoria`:
- `tests/memoria/memoria-banco.test.ts`: 18 casos, com o banco real (todas as migrations), RLS e gatilhos, e o
  serviço TypeScript de ponta a ponta, incluindo a versão do conteúdo das evidências e a autorização das decisões;
- `tests/memoria/memoria-conteudo.test.ts`: 7 casos, com regras puras.

Por padrão o banco é o PGlite. Com `MEMORIA_PG_URL` e `MEMORIA_PG_MODULE`, a mesma bateria roda num PostgreSQL de
verdade, num banco descartável. **Nunca aponte para a produção.**

## Limitações conhecidas

- **Evidência automatizada confia no servidor.** Qualquer código com a chave de serviço pode registrar um CI
  aprovado (com referência). O banco não confere a execução citada: essa conferência fica com o fluxo do servidor
  que for registrar (por exemplo, a Central com OIDC, numa fase futura). O servidor, porém, não valida nada sozinho:
  a validação ainda exige a revisão e a decisão de um usuário autorizado.
- **Independência mínima.** A regra impede que o autor da última alteração do conteúdo registre a revisão. Ela não
  impede que um segundo administrador da mesma empresa revise, nem garante independência real numa empresa com
  uma pessoa só. Quem valida pode ser o mesmo que revisou.
- **Superusuário do banco.** O dono das tabelas (`postgres`) pode desligar gatilhos; nenhuma regra de banco
  resiste a ele. As garantias valem para `authenticated`, `anon` e `service_role`.

- A detecção de dado pessoal é por padrão de texto: pega CPF/CNPJ formatados, e-mail e telefone brasileiro,
  mas não nomes ou endereços.
- A detecção de instrução maliciosa é por lista de padrões: reduz o risco, não o elimina. A defesa principal é
  tratar todo registro como dado.
- Na CI isolada, os testes novos rodam como "testes do patch" enquanto o PR está aberto. Depois do merge, o
  executor só roda `tests/unit.test.ts` e `tests/correcoes/**`. Manter `tests/memoria/**` na CI permanente exige
  ajustar a lista do executor, que é área de segurança e precisa de revisão própria.
- Exclusão de memória (direito ao esquecimento de um registro isolado) não existe: só pelos estados, ou com a
  exclusão da empresa.
