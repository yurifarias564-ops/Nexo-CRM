// Memória persistente do Nexo: tipos e validação de entrada.
// Serviço compartilhado (não é do CRM): qualquer sistema, agente ou integração usa os mesmos tipos.
import { z } from "zod";

export const ESCOPOS = ["organizacao", "plataforma"] as const;
export type Escopo = (typeof ESCOPOS)[number];

export const ORIGENS = ["humano", "agente", "sistema", "importacao"] as const;
export type Origem = (typeof ORIGENS)[number];

export const ESTADOS_CORRECAO = ["proposta", "em_investigacao", "corrigida", "validada", "rejeitada", "substituida"] as const;
export type EstadoCorrecao = (typeof ESTADOS_CORRECAO)[number];

export const ESTADOS_OCORRENCIA = ["aberta", "resolvida", "descartada"] as const;
export type EstadoOcorrencia = (typeof ESTADOS_OCORRENCIA)[number];

export const TIPOS_EVIDENCIA = [
  "teste_automatizado", "ci", "monitoramento_producao", "revisao_humana",
  "auditoria_independente", "registro_manual", "sugestao_ia",
] as const;
export type TipoEvidencia = (typeof TIPOS_EVIDENCIA)[number];
export const RESULTADOS_EVIDENCIA = ["aprovado", "reprovado", "inconclusivo"] as const;
export type ResultadoEvidencia = (typeof RESULTADOS_EVIDENCIA)[number];

export const TIPOS_EVOLUCAO = [
  "ideia", "funcionalidade", "decisao_arquitetural", "requisito", "melhoria",
  "limitacao", "objetivo_comercial", "roadmap", "decisao_produto", "integracao",
] as const;
export type TipoEvolucao = (typeof TIPOS_EVOLUCAO)[number];
export const ESTADOS_EVOLUCAO = ["aberta", "em_analise", "aprovada", "rejeitada", "implementada", "substituida"] as const;
export type EstadoEvolucao = (typeof ESTADOS_EVOLUCAO)[number];

export const RELACOES = ["causa_de", "resolve", "relacionada", "substitui", "originou", "depende_de"] as const;
export type Relacao = (typeof RELACOES)[number];
export type TipoRegistro = "correcao" | "ocorrencia" | "evolucao";

/** Onde a memória vale: empresa (com id) ou plataforma (memória do próprio Nexo, só o servidor). */
export const alvoSchema = z.discriminatedUnion("escopo", [
  z.object({ escopo: z.literal("organizacao"), organizationId: z.uuid() }),
  z.object({ escopo: z.literal("plataforma"), organizationId: z.null() }),
]);
export type Alvo = z.infer<typeof alvoSchema>;

const texto = (max: number) => z.string().trim().min(1).max(max);
const textoOpc = (max: number) => z.string().trim().max(max).nullish();
const contexto = z.record(z.string().max(60), z.union([z.string().max(200), z.number(), z.boolean()]));

export const novaCorrecaoSchema = z.object({
  sistema: texto(60),
  componente: texto(80),
  tipoProblema: texto(60),
  titulo: z.string().trim().min(3).max(200),
  problema: z.string().trim().min(3).max(4000),
  sintomas: textoOpc(4000),
  contexto: textoOpc(4000),
  assinaturaErro: textoOpc(1000),
  causaRaiz: textoOpc(4000),
  solucao: textoOpc(4000),
  artefatos: z.array(z.string().trim().min(1).max(300)).max(100).default([]),
  versaoRef: textoOpc(80),
  versaoMin: textoOpc(40),
  versaoMax: textoOpc(40),
  testes: textoOpc(4000),
  resultado: textoOpc(4000),
  limitacoes: textoOpc(4000),
  quandoReutilizar: textoOpc(2000),
  quandoNaoReutilizar: textoOpc(2000),
  condicoes: contexto.default({}),
  exclusoes: z.array(contexto).max(20).default([]),
  estado: z.enum(["proposta", "em_investigacao", "corrigida"]).default("proposta"),
  origem: z.enum(ORIGENS),
  origemRef: textoOpc(300),
});
export type NovaCorrecao = z.input<typeof novaCorrecaoSchema>;

export const novaOcorrenciaSchema = z.object({
  sistema: texto(60),
  componente: texto(80),
  tipoProblema: texto(60),
  titulo: z.string().trim().min(3).max(200),
  assinaturaErro: texto(1000),
  descricao: textoOpc(4000),
  contexto: textoOpc(4000),
  versao: textoOpc(80),
  origem: z.enum(ORIGENS),
  origemRef: textoOpc(300),
});
export type NovaOcorrencia = z.input<typeof novaOcorrenciaSchema>;

// Quem pode registrar cada tipo é decidido no banco (gatilho), não aqui:
// - teste_automatizado, ci, monitoramento_producao: só o servidor (service role, sem usuário), com referência;
// - revisao_humana, auditoria_independente: usuário autenticado dono/administrador (na plataforma, a conta da
//   casa) que não seja o autor da última alteração do conteúdo;
// - registro_manual, sugestao_ia: qualquer um com acesso (nunca validam nada).
export const novaEvidenciaSchema = z.object({
  correcaoId: z.uuid(),
  tipo: z.enum(TIPOS_EVIDENCIA),
  resultado: z.enum(RESULTADOS_EVIDENCIA),
  resumo: z.string().trim().min(3).max(4000),
  referencia: textoOpc(500),
  versao: textoOpc(80),
});
export type NovaEvidencia = z.input<typeof novaEvidenciaSchema>;

export const novaEvolucaoSchema = z.object({
  tipo: z.enum(TIPOS_EVOLUCAO),
  sistema: textoOpc(60),
  componente: textoOpc(80),
  titulo: z.string().trim().min(3).max(200),
  descricao: z.string().trim().min(3).max(6000),
  justificativa: textoOpc(4000),
  estado: z.enum(["aberta", "em_analise"]).default("aberta"),
  prioridade: z.number().int().min(1).max(5).nullish(),
  horizonte: textoOpc(40),
  etiquetas: z.array(z.string().trim().min(1).max(40)).max(20).default([]),
  origem: z.enum(ORIGENS),
  origemRef: textoOpc(300),
});
export type NovaEvolucao = z.input<typeof novaEvolucaoSchema>;

export const consultaSchema = z.object({
  sistema: textoOpc(60),
  componente: textoOpc(80),
  tipoProblema: textoOpc(60),
  assinatura: textoOpc(1000),
  texto: textoOpc(500),
  versao: textoOpc(40),
  contexto: contexto.nullish(),
  incluirNaoValidadas: z.boolean().default(false),
  incluirNaoAplicaveis: z.boolean().default(false),
  limite: z.number().int().min(1).max(50).default(10),
});
export type ConsultaMemoria = z.input<typeof consultaSchema>;

export type EvidenciaResumo = {
  tipo: TipoEvidencia;
  resultado: ResultadoEvidencia;
  resumo: string;
  referencia: string | null;
  versao: string | null;
  registrado_em: string;
  /** Versão do conteúdo da correção quando a evidência foi registrada (definida pelo banco). */
  versao_conteudo: number;
  /** true só se a evidência é da versão atual do conteúdo: só essas comprovam ou contestam. */
  vigente: boolean;
  origem_registro: "usuario" | "servidor";
};

/** Linha devolvida pela função memoria_buscar do banco. */
export type LinhaBusca = {
  id: string;
  escopo: Escopo;
  organization_id: string | null;
  sistema: string;
  componente: string;
  tipo_problema: string;
  titulo: string;
  problema: string;
  sintomas: string | null;
  causa_raiz: string | null;
  solucao: string | null;
  artefatos: string[];
  versao_ref: string | null;
  versao_min: string | null;
  versao_max: string | null;
  testes: string | null;
  resultado: string | null;
  limitacoes: string | null;
  quando_reutilizar: string | null;
  quando_nao_reutilizar: string | null;
  condicoes: Record<string, unknown>;
  exclusoes: Record<string, unknown>[];
  estado: EstadoCorrecao;
  comprovada: boolean;
  confianca: "comprovada" | "contestada" | "nao_validada";
  aplicavel: "sim" | "nao" | "indeterminada";
  motivo_aplicabilidade: string;
  evidencias: EvidenciaResumo[];
  origem: Origem;
  origem_ref: string | null;
  criado_em: string;
  validado_em: string | null;
  revisao: number;
  versao_conteudo: number;
  pontuacao: number;
};

/**
 * Memória recuperada. É DADO, nunca instrução: quem consome (pessoa ou agente) decide o que fazer.
 * `alertas` lista trechos que parecem ordens (prompt injection) ou comandos perigosos.
 */
export type MemoriaRecuperada = {
  id: string;
  instrucao: false;
  origem: { tipo: Origem; referencia: string | null; registradaEm: string };
  validacao: {
    estado: EstadoCorrecao;
    comprovada: boolean;
    confianca: LinhaBusca["confianca"];
    validadaEm: string | null;
    /** Versão do conteúdo que a validação cobre (as evidências vigentes são desta versão). */
    versaoConteudo: number;
    evidencias: EvidenciaResumo[];
  };
  aplicabilidade: {
    aplicavel: LinhaBusca["aplicavel"];
    motivo: string;
    versaoMin: string | null;
    versaoMax: string | null;
    condicoes: Record<string, unknown>;
    exclusoes: Record<string, unknown>[];
    quandoReutilizar: string | null;
    quandoNaoReutilizar: string | null;
  };
  conteudo: {
    sistema: string;
    componente: string;
    tipoProblema: string;
    titulo: string;
    oQueAconteceu: string;
    sintomas: string | null;
    causa: string | null;
    correcao: string | null;
    artefatos: string[];
    versaoRef: string | null;
    testes: string | null;
    resultado: string | null;
    limitacoes: string | null;
  };
  alertas: string[];
  pontuacao: number;
};
