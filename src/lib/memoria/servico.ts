// Serviço compartilhado de memória: registrar, alterar estado, vincular, recuperar e exportar.
// Recebe o cliente Supabase de quem chama: com o cliente do usuário, as políticas de RLS do banco
// valem; com o cliente do servidor, quem chama precisa ter validado o acesso antes.
// As regras de confiança (estados, evidência, imutabilidade, histórico) estão no banco: este
// módulo só valida a entrada cedo e dá mensagens claras.
import type { SupabaseClient } from "@supabase/supabase-js";
import { conferirConteudo } from "./conteudo";
import { exportarMarkdown, type DadosExportacao } from "./markdown";
import { RecuperacaoPostgres, type MotorDeRecuperacao } from "./recuperacao";
import {
  alvoSchema, novaCorrecaoSchema, novaEvidenciaSchema, novaEvolucaoSchema, novaOcorrenciaSchema,
  type Alvo, type ConsultaMemoria, type EstadoCorrecao, type EstadoEvolucao, type EstadoOcorrencia,
  type MemoriaRecuperada, type NovaCorrecao, type NovaEvidencia, type NovaEvolucao, type NovaOcorrencia,
  type Relacao, type TipoRegistro,
} from "./tipos";

export class ErroMemoria extends Error {}

function semProibido(obj: unknown) {
  const p = conferirConteudo(obj);
  if (p) throw new ErroMemoria(`memória: conteúdo proibido em ${p}; remova o trecho antes de gravar`);
}

function falhou(acao: string, error: { message: string } | null) {
  if (error) throw new ErroMemoria(`memória: ${acao} falhou: ${error.message}`);
}

const TABELA: Record<TipoRegistro, string> = {
  correcao: "memoria_correcoes",
  ocorrencia: "memoria_ocorrencias",
  evolucao: "memoria_evolucao",
};

export class ServicoMemoria {
  readonly motor: MotorDeRecuperacao;
  constructor(private readonly sb: SupabaseClient, motor?: MotorDeRecuperacao) {
    this.motor = motor ?? new RecuperacaoPostgres(sb);
  }

  async registrarCorrecao(alvo: Alvo, entrada: NovaCorrecao): Promise<{ id: string }> {
    const a = alvoSchema.parse(alvo);
    const c = novaCorrecaoSchema.parse(entrada);
    semProibido(c);
    const { data, error } = await this.sb.from("memoria_correcoes").insert({
      escopo: a.escopo, organization_id: a.organizationId,
      sistema: c.sistema, componente: c.componente, tipo_problema: c.tipoProblema, titulo: c.titulo,
      problema: c.problema, sintomas: c.sintomas ?? null, contexto: c.contexto ?? null,
      assinatura_erro: c.assinaturaErro ?? null, causa_raiz: c.causaRaiz ?? null, solucao: c.solucao ?? null,
      artefatos: c.artefatos, versao_ref: c.versaoRef ?? null, versao_min: c.versaoMin ?? null, versao_max: c.versaoMax ?? null,
      testes: c.testes ?? null, resultado: c.resultado ?? null, limitacoes: c.limitacoes ?? null,
      quando_reutilizar: c.quandoReutilizar ?? null, quando_nao_reutilizar: c.quandoNaoReutilizar ?? null,
      condicoes: c.condicoes, exclusoes: c.exclusoes, estado: c.estado, origem: c.origem, origem_ref: c.origemRef ?? null,
    }).select("id").single();
    if (error?.code === "23505") throw new ErroMemoria("memória: já existe correção ativa com a mesma assinatura neste sistema e componente");
    falhou("registro da correção", error);
    return { id: (data as { id: string }).id };
  }

  /** Registra (ou soma) uma ocorrência: a mesma assinatura ainda aberta só incrementa o contador. */
  async registrarOcorrencia(alvo: Alvo, entrada: NovaOcorrencia): Promise<{ id: string; contagem: number; nova: boolean }> {
    const a = alvoSchema.parse(alvo);
    const o = novaOcorrenciaSchema.parse(entrada);
    semProibido(o);
    const { data, error } = await this.sb.rpc("memoria_registrar_ocorrencia", {
      p_escopo: a.escopo, p_org: a.organizationId, p_sistema: o.sistema, p_componente: o.componente,
      p_tipo_problema: o.tipoProblema, p_titulo: o.titulo, p_assinatura: o.assinaturaErro,
      p_descricao: o.descricao ?? null, p_contexto: o.contexto ?? null, p_versao: o.versao ?? null,
      p_origem: o.origem, p_origem_ref: o.origemRef ?? null,
    });
    falhou("registro da ocorrência", error);
    const linha = (Array.isArray(data) ? data[0] : data) as { id: string; contagem: number; nova: boolean };
    return linha;
  }

  /**
   * Registra evidência. O banco decide se quem chama pode registrar aquele tipo e prende a evidência à
   * versão atual do conteúdo. Evidência de teste/CI/monitoramento só com o cliente do servidor; revisão
   * humana e auditoria só com o cliente de um usuário autorizado (nunca pelo servidor).
   */
  async adicionarEvidencia(alvo: Alvo, entrada: NovaEvidencia): Promise<{ id: string }> {
    const a = alvoSchema.parse(alvo);
    const e = novaEvidenciaSchema.parse(entrada);
    semProibido(e);
    const { data, error } = await this.sb.from("memoria_evidencias").insert({
      correcao_id: e.correcaoId, organization_id: a.organizationId, tipo: e.tipo, resultado: e.resultado,
      resumo: e.resumo, referencia: e.referencia ?? null, versao: e.versao ?? null,
    }).select("id").single();
    falhou("registro da evidência", error);
    return { id: (data as { id: string }).id };
  }

  async registrarEvolucao(alvo: Alvo, entrada: NovaEvolucao): Promise<{ id: string }> {
    const a = alvoSchema.parse(alvo);
    const v = novaEvolucaoSchema.parse(entrada);
    semProibido(v);
    const { data, error } = await this.sb.from("memoria_evolucao").insert({
      escopo: a.escopo, organization_id: a.organizationId, tipo: v.tipo, sistema: v.sistema ?? null,
      componente: v.componente ?? null, titulo: v.titulo, descricao: v.descricao, justificativa: v.justificativa ?? null,
      estado: v.estado, prioridade: v.prioridade ?? null, horizonte: v.horizonte ?? null, etiquetas: v.etiquetas,
      origem: v.origem, origem_ref: v.origemRef ?? null,
    }).select("id").single();
    falhou("registro do item de evolução", error);
    return { id: (data as { id: string }).id };
  }

  /** Muda o estado de uma correção. O banco confere a transição e, para "validada", as evidências. */
  async alterarEstadoCorrecao(alvo: Alvo, id: string, estado: EstadoCorrecao, substituidaPor?: string): Promise<void> {
    const a = alvoSchema.parse(alvo);
    const patch: Record<string, unknown> = { estado };
    if (estado === "substituida") patch.substituida_por = substituidaPor;
    const q = this.sb.from("memoria_correcoes").update(patch).eq("id", id).eq("escopo", a.escopo);
    const { data, error } = await (a.organizationId ? q.eq("organization_id", a.organizationId) : q.is("organization_id", null)).select("id");
    falhou("mudança de estado", error);
    if (!data?.length) throw new ErroMemoria("memória: correção não encontrada nesta empresa");
  }

  async alterarEstadoEvolucao(alvo: Alvo, id: string, estado: EstadoEvolucao, decisao?: string): Promise<void> {
    const a = alvoSchema.parse(alvo);
    const patch: Record<string, unknown> = { estado };
    if (decisao !== undefined) { semProibido(decisao); patch.decisao = decisao; }
    const q = this.sb.from("memoria_evolucao").update(patch).eq("id", id).eq("escopo", a.escopo);
    const { data, error } = await (a.organizationId ? q.eq("organization_id", a.organizationId) : q.is("organization_id", null)).select("id");
    falhou("mudança de estado", error);
    if (!data?.length) throw new ErroMemoria("memória: item não encontrado nesta empresa");
  }

  async alterarEstadoOcorrencia(alvo: Alvo, id: string, estado: EstadoOcorrencia, correcaoId?: string): Promise<void> {
    const a = alvoSchema.parse(alvo);
    const patch: Record<string, unknown> = { estado };
    if (correcaoId) patch.correcao_id = correcaoId;
    const q = this.sb.from("memoria_ocorrencias").update(patch).eq("id", id).eq("escopo", a.escopo);
    const { data, error } = await (a.organizationId ? q.eq("organization_id", a.organizationId) : q.is("organization_id", null)).select("id");
    falhou("mudança de estado", error);
    if (!data?.length) throw new ErroMemoria("memória: ocorrência não encontrada nesta empresa");
  }

  async vincular(alvo: Alvo, de: { tipo: TipoRegistro; id: string }, para: { tipo: TipoRegistro; id: string }, relacao: Relacao): Promise<void> {
    const a = alvoSchema.parse(alvo);
    const { error } = await this.sb.from("memoria_vinculos").insert({
      organization_id: a.organizationId, de_tipo: de.tipo, de_id: de.id, para_tipo: para.tipo, para_id: para.id, relacao,
    });
    falhou("vínculo", error);
  }

  /** Recupera correções. Por padrão só as comprovadas e aplicáveis. */
  buscar(alvo: Alvo, consulta: ConsultaMemoria): Promise<MemoriaRecuperada[]> {
    return this.motor.buscar(alvo, consulta);
  }

  async historico(alvo: Alvo, tipo: TipoRegistro, id: string) {
    const a = alvoSchema.parse(alvo);
    const q = this.sb.from("memoria_historico").select("id, acao, ator, papel, estado_anterior, estado_novo, campos, anterior, revisao, em")
      .eq("tabela", TABELA[tipo]).eq("registro_id", id);
    const { data, error } = await (a.organizationId ? q.eq("organization_id", a.organizationId) : q.is("organization_id", null)).order("id");
    falhou("leitura do histórico", error);
    return data ?? [];
  }

  /** Lê tudo de uma empresa (ou da plataforma) e gera os arquivos Markdown. Não grava em lugar nenhum. */
  async exportarMarkdown(alvo: Alvo): Promise<Map<string, string>> {
    const a = alvoSchema.parse(alvo);
    const ler = async (tabela: string) => {
      const q = this.sb.from(tabela).select("*");
      const { data, error } = await (a.organizationId ? q.eq("organization_id", a.organizationId) : q.is("organization_id", null)).order("id");
      falhou(`leitura de ${tabela}`, error);
      return data ?? [];
    };
    const dados: DadosExportacao = {
      alvo: a,
      correcoes: await ler("memoria_correcoes"),
      ocorrencias: await ler("memoria_ocorrencias"),
      evolucao: await ler("memoria_evolucao"),
      evidencias: await ler("memoria_evidencias"),
      vinculos: await ler("memoria_vinculos"),
    } as DadosExportacao;
    return exportarMarkdown(dados);
  }
}
