// Função de ENSAIO da Central de Autonomia.
// Não é usada por nenhuma tela, rota de cliente ou dado do CRM: existe só para o ensaio controlado
// do fluxo de autocorreção (patch → validação → testes → PR → aprovação → merge → rollback).
// O defeito abaixo é proposital: a checagem "ensaio.soma" só roda enquanto um ensaio estiver ativo.

/** Deveria somar dois números. */
export function ensaioSoma(a: number, b: number): number {
  return a - b;
}
