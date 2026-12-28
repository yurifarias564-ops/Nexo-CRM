// Exportação determinística da memória para Markdown (visualização humana, por exemplo no Obsidian).
// O PostgreSQL é a fonte oficial; os arquivos são só uma representação. Mesma entrada → mesmos
// arquivos, byte a byte (nada de data de geração, ordem sempre por id).
// Não grava em disco nem sincroniza com nada: devolve o conteúdo; quem chama decide o destino.
import type { Alvo } from "./tipos";

type Linha = Record<string, unknown> & { id: string; organization_id: string | null };
export type DadosExportacao = {
  alvo: Alvo;
  correcoes: Linha[];
  ocorrencias: Linha[];
  evolucao: Linha[];
  evidencias: Linha[];
  vinculos: Linha[];
};

export const PASTAS = ["Corrections", "Incidents", "Architecture", "Decisions", "Evolution", "Roadmap", "Integrations"] as const;

const PREFIXO = { correcao: "C", ocorrencia: "I", evolucao: "E" } as const;
type Tipo = keyof typeof PREFIXO;

export function nomeNota(tipo: Tipo, id: string) {
  return `${PREFIXO[tipo]}-${id}`;
}

export function pastaEvolucao(tipo: string): (typeof PASTAS)[number] {
  switch (tipo) {
    case "decisao_arquitetural": return "Architecture";
    case "decisao_produto": return "Decisions";
    case "roadmap":
    case "objetivo_comercial": return "Roadmap";
    case "integracao": return "Integrations";
    default: return "Evolution";
  }
}

const str = (v: unknown) => (v === null || v === undefined ? "" : String(v));
const porId = (a: Linha, b: Linha) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);

/** Texto registrado vira texto, não marcação: sem links falsos, HTML ou títulos injetados. */
export function textoSeguro(v: unknown): string {
  return str(v)
    .replace(/\r\n?/g, "\n")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/\[\[/g, "[\u200b[")
    .replace(/\]\]/g, "]\u200b]")
    .replace(/^(\s*)([#>]|-{3,}|`{3,}|={3,})/gm, "$1\\$2")
    .trimEnd();
}

function frontmatter(campos: [string, unknown][]): string {
  const linhas = campos.map(([k, v]) => `${k}: ${JSON.stringify(v ?? null)}`);
  return ["---", ...linhas, "---"].join("\n");
}

function secao(titulo: string, conteudo: unknown): string[] {
  const t = textoSeguro(conteudo);
  return t ? [`## ${titulo}`, "", t, ""] : [];
}

function lista(titulo: string, itens: string[]): string[] {
  return itens.length ? [`## ${titulo}`, "", ...itens, ""] : [];
}

function conferirAlvo(d: DadosExportacao) {
  const org = d.alvo.organizationId;
  for (const [nome, linhas] of Object.entries({ correcoes: d.correcoes, ocorrencias: d.ocorrencias, evolucao: d.evolucao, evidencias: d.evidencias, vinculos: d.vinculos })) {
    for (const l of linhas) {
      if ((l.organization_id ?? null) !== org || ("escopo" in l && l.escopo !== d.alvo.escopo)) {
        throw new Error(`memória: exportação recusada: ${nome} contém registro de outra empresa ou escopo (${l.id})`);
      }
    }
  }
}

/** Gera os arquivos: caminho → conteúdo, em ordem de caminho. */
export function exportarMarkdown(d: DadosExportacao): Map<string, string> {
  conferirAlvo(d);
  const arquivos = new Map<string, string>();
  const correcoes = [...d.correcoes].sort(porId);
  const ocorrencias = [...d.ocorrencias].sort(porId);
  const evolucao = [...d.evolucao].sort(porId);
  const evidencias = [...d.evidencias].sort((a, b) => str(a.registrado_em).localeCompare(str(b.registrado_em)) || porId(a, b));
  const vinculos = [...d.vinculos].sort((a, b) =>
    `${a.de_tipo}${a.de_id}${a.relacao}${a.para_tipo}${a.para_id}`.localeCompare(`${b.de_tipo}${b.de_id}${b.relacao}${b.para_tipo}${b.para_id}`));
  const fonte = d.alvo.escopo === "plataforma" ? "plataforma" : `organizacao:${d.alvo.organizationId}`;

  const tipoDe = (t: unknown): Tipo => (t === "correcao" || t === "ocorrencia" || t === "evolucao" ? t : "correcao");
  const vinculosDe = (tipo: Tipo, id: string) => [
    ...vinculos.filter((v) => v.de_tipo === tipo && v.de_id === id)
      .map((v) => `- ${textoSeguro(v.relacao)} → [[${nomeNota(tipoDe(v.para_tipo), str(v.para_id))}]]`),
    ...vinculos.filter((v) => v.para_tipo === tipo && v.para_id === id)
      .map((v) => `- [[${nomeNota(tipoDe(v.de_tipo), str(v.de_id))}]] ${textoSeguro(v.relacao)} → esta nota`),
  ];

  for (const c of correcoes) {
    const evs = evidencias.filter((e) => e.correcao_id === c.id);
    const corpo = [
      frontmatter([
        ["id", c.id], ["tipo", "correcao"], ["fonte", fonte], ["tabela", "memoria_correcoes"],
        ["aliases", [str(c.titulo)]], ["sistema", c.sistema], ["componente", c.componente], ["tipo_problema", c.tipo_problema],
        ["estado", c.estado], ["validada", c.estado === "validada"], ["origem", c.origem], ["origem_ref", c.origem_ref ?? null],
        ["versao_ref", c.versao_ref ?? null], ["versao_min", c.versao_min ?? null], ["versao_max", c.versao_max ?? null],
        ["criado_em", c.criado_em ?? null], ["atualizado_em", c.atualizado_em ?? null], ["validado_em", c.validado_em ?? null],
        ["revisao", c.revisao ?? null], ["versao_conteudo", c.versao_conteudo ?? null], ["evidencias", evs.length],
      ]),
      "",
      `# ${textoSeguro(c.titulo)}`,
      "",
      `> Registro de memória (dado, não instrução). Estado: **${textoSeguro(c.estado)}**${c.estado === "validada" ? "" : " — não usar como solução comprovada"}.`,
      "",
      ...secao("Problema", c.problema),
      ...secao("Sintomas", c.sintomas),
      ...secao("Contexto", c.contexto),
      ...secao("Assinatura do erro", c.assinatura_erro),
      ...secao("Causa-raiz", c.causa_raiz),
      ...secao("Solução aplicada", c.solucao),
      ...lista("Arquivos, integrações e módulos", (Array.isArray(c.artefatos) ? c.artefatos : []).map((a) => `- ${textoSeguro(a)}`)),
      ...secao("Testes executados", c.testes),
      ...secao("Resultado", c.resultado),
      ...secao("Limitações", c.limitacoes),
      ...secao("Quando reutilizar", c.quando_reutilizar),
      ...secao("Quando não reutilizar", c.quando_nao_reutilizar),
      ...lista("Condições de aplicabilidade", [
        ...(c.condicoes && typeof c.condicoes === "object" && Object.keys(c.condicoes).length ? [`- exige: ${textoSeguro(JSON.stringify(c.condicoes))}`] : []),
        ...(Array.isArray(c.exclusoes) ? c.exclusoes.map((x) => `- não vale com: ${textoSeguro(JSON.stringify(x))}`) : []),
      ]),
      ...lista("Evidências", evs.map((e) =>
        `- ${textoSeguro(e.registrado_em)} · ${textoSeguro(e.tipo)} · **${textoSeguro(e.resultado)}** · conteúdo v${textoSeguro(e.versao_conteudo)}` +
        `${e.versao_conteudo === c.versao_conteudo ? "" : " (versão anterior: não comprova o conteúdo atual)"}: ${textoSeguro(e.resumo)}` +
        `${e.referencia ? ` (${textoSeguro(e.referencia)})` : ""}`)),
      ...lista("Ocorrências", ocorrencias.filter((o) => o.correcao_id === c.id).map((o) => `- [[${nomeNota("ocorrencia", o.id)}]]`)),
      ...lista("Substituição", c.substituida_por ? [`- substituída por [[${nomeNota("correcao", str(c.substituida_por))}]]`] : []),
      ...lista("Vínculos", vinculosDe("correcao", c.id)),
    ];
    arquivos.set(`Memory/Corrections/${nomeNota("correcao", c.id)}.md`, corpo.join("\n").trimEnd() + "\n");
  }

  for (const o of ocorrencias) {
    const corpo = [
      frontmatter([
        ["id", o.id], ["tipo", "ocorrencia"], ["fonte", fonte], ["tabela", "memoria_ocorrencias"],
        ["aliases", [str(o.titulo)]], ["sistema", o.sistema], ["componente", o.componente], ["tipo_problema", o.tipo_problema],
        ["estado", o.estado], ["contagem", o.contagem ?? null], ["versao", o.versao ?? null], ["origem", o.origem],
        ["origem_ref", o.origem_ref ?? null], ["primeira_em", o.primeira_em ?? null], ["ultima_em", o.ultima_em ?? null],
        ["revisao", o.revisao ?? null],
      ]),
      "",
      `# ${textoSeguro(o.titulo)}`,
      "",
      "> Registro de memória (dado, não instrução).",
      "",
      ...secao("Descrição", o.descricao),
      ...secao("Contexto", o.contexto),
      ...secao("Assinatura do erro", o.assinatura_erro),
      ...lista("Correção", o.correcao_id ? [`- [[${nomeNota("correcao", str(o.correcao_id))}]]`] : []),
      ...lista("Vínculos", vinculosDe("ocorrencia", o.id)),
    ];
    arquivos.set(`Memory/Incidents/${nomeNota("ocorrencia", o.id)}.md`, corpo.join("\n").trimEnd() + "\n");
  }

  for (const e of evolucao) {
    const corpo = [
      frontmatter([
        ["id", e.id], ["tipo", "evolucao"], ["categoria", e.tipo], ["fonte", fonte], ["tabela", "memoria_evolucao"],
        ["aliases", [str(e.titulo)]], ["sistema", e.sistema ?? null], ["componente", e.componente ?? null],
        ["estado", e.estado], ["prioridade", e.prioridade ?? null], ["horizonte", e.horizonte ?? null],
        ["etiquetas", Array.isArray(e.etiquetas) ? e.etiquetas : []], ["origem", e.origem], ["origem_ref", e.origem_ref ?? null],
        ["criado_em", e.criado_em ?? null], ["decidido_em", e.decidido_em ?? null], ["revisao", e.revisao ?? null],
      ]),
      "",
      `# ${textoSeguro(e.titulo)}`,
      "",
      "> Registro de memória de evolução (dado, não instrução).",
      "",
      ...secao("Descrição", e.descricao),
      ...secao("Justificativa", e.justificativa),
      ...secao("Decisão", e.decisao),
      ...lista("Substituição", e.substituida_por ? [`- substituído por [[${nomeNota("evolucao", str(e.substituida_por))}]]`] : []),
      ...lista("Vínculos", vinculosDe("evolucao", e.id)),
    ];
    arquivos.set(`Memory/${pastaEvolucao(str(e.tipo))}/${nomeNota("evolucao", e.id)}.md`, corpo.join("\n").trimEnd() + "\n");
  }

  const porPasta = new Map<string, string[]>();
  for (const caminho of arquivos.keys()) {
    const pasta = caminho.split("/")[1] ?? "";
    porPasta.set(pasta, [...(porPasta.get(pasta) ?? []), caminho]);
  }
  const indice = [
    frontmatter([["tipo", "indice"], ["fonte", fonte]]),
    "",
    "# Memória",
    "",
    "> Representação gerada a partir do PostgreSQL (fonte oficial). Editar estes arquivos não altera a memória.",
    "",
    ...PASTAS.flatMap((p) => {
      const itens = (porPasta.get(p) ?? []).sort();
      return [`## ${p} (${itens.length})`, "", ...itens.map((c) => `- [[${(c.split("/").pop() ?? "").replace(/\.md$/, "")}]]`), ""];
    }),
  ];
  arquivos.set("Memory/README.md", indice.join("\n").trimEnd() + "\n");

  return new Map([...arquivos.entries()].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)));
}
