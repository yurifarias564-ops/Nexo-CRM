// Motor de recuperação da memória. A primeira versão é determinística (PostgreSQL: assinatura
// normalizada, filtros exatos e busca textual), sem serviço pago nem embeddings. A interface
// permite acrescentar depois um motor semântico sem mudar quem consome.
import type { SupabaseClient } from "@supabase/supabase-js";
import { alertasDeInstrucao } from "./conteudo";
import { alvoSchema, consultaSchema, type Alvo, type ConsultaMemoria, type LinhaBusca, type MemoriaRecuperada } from "./tipos";

export interface MotorDeRecuperacao {
  readonly nome: string;
  buscar(alvo: Alvo, consulta: ConsultaMemoria): Promise<MemoriaRecuperada[]>;
}

/** Converte a linha do banco no formato entregue a pessoas e agentes (sempre dado, nunca instrução). */
export function paraMemoriaRecuperada(l: LinhaBusca): MemoriaRecuperada {
  return {
    id: l.id,
    instrucao: false,
    origem: { tipo: l.origem, referencia: l.origem_ref, registradaEm: l.criado_em },
    validacao: {
      estado: l.estado,
      comprovada: l.comprovada === true && l.confianca === "comprovada",
      confianca: l.confianca,
      validadaEm: l.validado_em,
      versaoConteudo: l.versao_conteudo,
      evidencias: l.evidencias ?? [],
    },
    aplicabilidade: {
      aplicavel: l.aplicavel,
      motivo: l.motivo_aplicabilidade,
      versaoMin: l.versao_min,
      versaoMax: l.versao_max,
      condicoes: l.condicoes ?? {},
      exclusoes: l.exclusoes ?? [],
      quandoReutilizar: l.quando_reutilizar,
      quandoNaoReutilizar: l.quando_nao_reutilizar,
    },
    conteudo: {
      sistema: l.sistema,
      componente: l.componente,
      tipoProblema: l.tipo_problema,
      titulo: l.titulo,
      oQueAconteceu: l.problema,
      sintomas: l.sintomas,
      causa: l.causa_raiz,
      correcao: l.solucao,
      artefatos: l.artefatos ?? [],
      versaoRef: l.versao_ref,
      testes: l.testes,
      resultado: l.resultado,
      limitacoes: l.limitacoes,
    },
    alertas: alertasDeInstrucao(l.titulo, l.problema, l.sintomas, l.causa_raiz, l.solucao, l.testes,
      l.resultado, l.limitacoes, l.quando_reutilizar, l.quando_nao_reutilizar, ...(l.evidencias ?? []).map((e) => e.resumo)),
    pontuacao: l.pontuacao,
  };
}

/** Parâmetros da função memoria_buscar a partir do alvo e da consulta (validados). */
export function parametrosBusca(alvo: Alvo, consulta: ConsultaMemoria) {
  const a = alvoSchema.parse(alvo);
  const c = consultaSchema.parse(consulta);
  return {
    p_escopo: a.escopo,
    p_org: a.organizationId,
    p_sistema: c.sistema ?? null,
    p_componente: c.componente ?? null,
    p_tipo_problema: c.tipoProblema ?? null,
    p_assinatura: c.assinatura ?? null,
    p_texto: c.texto ?? null,
    p_versao: c.versao ?? null,
    p_contexto: c.contexto ?? null,
    p_incluir_nao_validadas: c.incluirNaoValidadas,
    p_incluir_nao_aplicaveis: c.incluirNaoAplicaveis,
    p_limite: c.limite,
  };
}

/**
 * Motor determinístico sobre o PostgreSQL. Use o cliente do usuário (RLS vale) para memória de
 * empresa; o cliente do servidor só para o escopo "plataforma" ou depois de validar o acesso.
 */
export class RecuperacaoPostgres implements MotorDeRecuperacao {
  readonly nome = "postgres-deterministico";
  constructor(private readonly sb: SupabaseClient) {}

  async buscar(alvo: Alvo, consulta: ConsultaMemoria): Promise<MemoriaRecuperada[]> {
    const params = parametrosBusca(alvo, consulta);
    const { data, error } = await this.sb.rpc("memoria_buscar", params);
    if (error) throw new Error(`memória: busca falhou: ${error.message}`);
    const linhas = (data ?? []) as LinhaBusca[];
    // Defesa extra: nada de outra empresa ou de outro escopo passa, mesmo que o banco erre.
    return linhas
      .filter((l) => l.escopo === params.p_escopo && (l.organization_id ?? null) === params.p_org)
      .map(paraMemoriaRecuperada);
  }
}
