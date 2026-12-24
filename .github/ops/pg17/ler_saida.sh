#!/bin/bash
# A13-04 (14ª etapa): lê a saída de iniciar.sh como DADOS, nunca como código. Para ser usado com "source" por rodar.sh e
# pelos testes; define a função ler_saida_iniciar e nada mais.
#
# ler_saida_iniciar <node_modules do pg17> <saída de iniciar.sh>
#   - cada linha precisa ser CHAVE=valor, com CHAVE de uma lista fechada, sem repetir, e todas as chaves presentes;
#   - cada valor precisa casar inteiro com um formato estrito (só letras, dígitos e . _ / - : @ onde cabem);
#   - os valores precisam ser coerentes entre si (socket e senha dentro da pasta da instância, usuário com o mesmo id
#     da pasta, porta da URL igual à porta, binários dentro do node_modules dado);
#   - só então cada valor é atribuído com printf -v (o nome vem da lista fechada; o valor não é interpretado) e exportado.
#   Qualquer desvio: mensagem em stderr, nada é exportado e a função devolve 1.
ler_saida_iniciar() {
  local nm=$1 saida=$2 linha k v
  local -A formato=(
    [PGTESTE_DIR]='^/tmp/pg17-[0-9a-f]{8}$'
    [PGTESTE_BIN]='^/[A-Za-z0-9._/@+-]+$'
    [PGTESTE_USUARIO]='^pgt[0-9a-f]{8}$'
    [PGTESTE_PORTA]='^[1-9][0-9]{0,4}$'
    [PGTESTE_PID]='^[1-9][0-9]{0,9}$'
    [PGTESTE_VERSAO]='^[0-9]{1,3}(\.[0-9]{1,3}){0,2}$'
    [PGTESTE_SOCKET]='^/tmp/pg17-[0-9a-f]{8}/srv/sock$'
    [MIG_PG_URL]='^postgres://migracao@127\.0\.0\.1:[1-9][0-9]{0,4}/teste$'
    [MIG_PG_SENHA_ARQ]='^/tmp/pg17-[0-9a-f]{8}/cli/senha$'
  )
  local -A valor=()
  saida=${saida%$'\n'}   # uma quebra de linha final (a de quem gravou a saída num arquivo) não é linha a mais
  [[ "$saida" != *$'\r'* ]] || { echo "ler_saida: retorno de carro na saída" >&2; return 1; }   # (bash não guarda NUL em variável)
  while IFS= read -r linha || [ -n "$linha" ]; do
    [[ "$linha" =~ ^([A-Z_]+)=(.*)$ ]] || { echo "ler_saida: linha fora do formato CHAVE=valor" >&2; return 1; }
    k=${BASH_REMATCH[1]}; v=${BASH_REMATCH[2]}
    [[ -n "${formato[$k]+x}" ]] || { echo "ler_saida: chave inesperada: $k" >&2; return 1; }
    [[ -z "${valor[$k]+x}" ]] || { echo "ler_saida: chave repetida: $k" >&2; return 1; }
    [[ "$v" =~ ${formato[$k]} ]] || { echo "ler_saida: valor fora do formato em $k" >&2; return 1; }
    valor[$k]=$v
  done <<< "$saida"
  for k in "${!formato[@]}"; do [[ -n "${valor[$k]+x}" ]] || { echo "ler_saida: chave ausente: $k" >&2; return 1; }; done
  local d=${valor[PGTESTE_DIR]}
  [ "${valor[PGTESTE_SOCKET]}" = "$d/srv/sock" ] && [ "${valor[MIG_PG_SENHA_ARQ]}" = "$d/cli/senha" ] \
    && [ "${valor[PGTESTE_USUARIO]}" = "pgt${d#/tmp/pg17-}" ] \
    && [ "${valor[MIG_PG_URL]}" = "postgres://migracao@127.0.0.1:${valor[PGTESTE_PORTA]}/teste" ] \
    && [ "${valor[PGTESTE_BIN]}" = "$nm/@embedded-postgres/linux-x64/native/bin" ] \
    && (( ${valor[PGTESTE_PORTA]} <= 65535 )) \
    || { echo "ler_saida: valores incoerentes entre si" >&2; return 1; }
  for k in "${!formato[@]}"; do printf -v "$k" '%s' "${valor[$k]}"; export "${k?}"; done
  return 0
}
