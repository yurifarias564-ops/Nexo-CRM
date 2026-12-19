// Regras do histórico de migrations (supabase/historico-producao.json).
// Função pura: recebe o conteúdo dos arquivos e o mapa, devolve a lista de erros.
//
// Uma migration do repositório está em UMA de duas situações:
//  - APLICADA: aparece em "correspondencias", ligada a versões reais da produção. Não pode ser editada.
//  - PENDENTE: aparece em "fora_da_producao", com situação e justificativa. Ainda não foi aplicada; pode
//    mudar até ser aplicada. Nunca é contada como aplicada e nunca usa uma versão da produção.
// Arquivo que não está em nenhuma das duas reprova.
import { createHash } from "node:crypto";

export const SITUACOES_PENDENTES = ["pendente_de_aplicacao", "pendente_de_decisao"];

export const normalizarSql = (s) =>
  s.toLowerCase().replace(/\/\*[\s\S]*?\*\//g, "").replace(/--[^\n]*/g, "").replace(/\s+/g, "");
export const md5 = (s) => createHash("md5").update(s).digest("hex");

/**
 * @param {{ arquivos: Record<string, string>, manifesto: any }} entrada
 *   arquivos: nome do arquivo .sql → conteúdo (o que existe no repositório)
 * @returns {{ erros: string[], aplicadas: string[], pendentes: string[] }}
 */
export function verificarHistorico({ arquivos, manifesto }) {
  const erros = [];
  const noRepo = Object.keys(arquivos).filter((f) => f.endsWith(".sql")).sort();
  const existe = (f) => Object.prototype.hasOwnProperty.call(arquivos, f);
  const foraDaMain = manifesto.arquivos_ainda_fora_da_main ?? {};
  const aguardando = (f) => f in foraDaMain && !existe(f);
  const corr = manifesto.correspondencias ?? [];
  const pendentesDecl = manifesto.fora_da_producao ?? [];
  const hashes = manifesto.hash_dos_arquivos ?? {};
  const versaoDe = (f) => f.split("_")[0];

  // --- versões da produção ---
  const versoesProd = corr.flatMap((c) => (c.producao ?? []).map((p) => p.versao));
  if (versoesProd.length !== manifesto.total_producao) erros.push(`total de versões da produção no mapa (${versoesProd.length}) difere de total_producao (${manifesto.total_producao})`);
  if (new Set(versoesProd).size !== versoesProd.length) erros.push("versão da produção repetida no mapa");
  if (versoesProd.join() !== [...versoesProd].sort().join()) erros.push("correspondências fora da ordem da produção");

  // --- aplicadas ---
  const aplicadas = [...new Set(corr.flatMap((c) => c.arquivos ?? []))];
  for (const c of corr) {
    if (!(c.arquivos ?? []).length || !(c.producao ?? []).length) { erros.push("correspondência sem arquivo ou sem versão da produção"); continue; }
    const nomes = c.producao.map((p) => p.nome).join("+");
    if (c.relacao === "equivalente") {
      if (!c.nota || c.nota.length < 20) erros.push(`equivalente sem justificativa: ${nomes}`);
      continue;
    }
    if (c.relacao !== "identica") { erros.push(`relação desconhecida em ${nomes}: ${c.relacao}`); continue; }
    if (c.arquivos.some(aguardando)) continue;
    const faltando = c.arquivos.filter((f) => !existe(f));
    if (faltando.length) { erros.push(`arquivo aplicado não existe: ${faltando.join(", ")}`); continue; }
    const conjunto = md5(c.arquivos.map((f) => normalizarSql(arquivos[f])).join(""));
    const esperado = c.producao.length === 1 ? c.producao[0].hash : c.hash_conjunto;
    if (conjunto !== esperado) erros.push(`conteúdo diferente da produção: ${nomes}`);
  }
  const ordem = aplicadas.filter((f) => !aguardando(f));
  if (ordem.join() !== [...ordem].sort().join()) erros.push("ordem dos arquivos aplicados difere da ordem da produção");

  // Migration aplicada não pode ser editada
  for (const f of aplicadas.filter(existe)) {
    if (!(f in hashes)) erros.push(`migration aplicada sem hash registrado: ${f}`);
    else if (md5(normalizarSql(arquivos[f])) !== hashes[f]) erros.push(`migration já aplicada foi editada (crie uma nova): ${f}`);
  }
  for (const f of Object.keys(hashes)) {
    if (!existe(f) && !aguardando(f)) erros.push(`hash registrado para arquivo que não existe: ${f}`);
  }

  // --- pendentes ---
  const pendentes = [];
  const vistas = new Set();
  for (const p of pendentesDecl) {
    const f = p.arquivo;
    if (!f) { erros.push("pendente sem nome de arquivo"); continue; }
    if (vistas.has(f)) erros.push(`pendente declarada duas vezes: ${f}`);
    vistas.add(f);
    if (!existe(f)) erros.push(`pendente aponta para arquivo que não existe: ${f}`);
    if (!SITUACOES_PENDENTES.includes(p.situacao)) erros.push(`pendente com situação inválida (${p.situacao}): ${f}`);
    if (!p.nota || p.nota.length < 20) erros.push(`pendente sem justificativa: ${f}`);
    if (aplicadas.includes(f)) erros.push(`arquivo marcado como pendente E como aplicado: ${f}`);
    if (versoesProd.includes(versaoDe(f))) erros.push(`pendente usa uma versão que já existe na produção: ${f}`);
    if (existe(f)) pendentes.push(f);
  }

  // --- todo arquivo do repositório tem situação definida ---
  for (const f of noRepo) {
    if (!aplicadas.includes(f) && !vistas.has(f)) erros.push(`migration sem registro (declare como pendente em fora_da_producao ou registre como aplicada): ${f}`);
  }
  for (const f of noRepo) {
    if (!/^\d{14}_[a-z0-9_]+\.sql$/.test(f)) erros.push(`nome de arquivo fora do padrão versão_nome.sql: ${f}`);
  }
  if (new Set(noRepo.map(versaoDe)).size !== noRepo.length) erros.push("versão de arquivo repetida no repositório");

  return { erros, aplicadas: aplicadas.filter(existe), pendentes: pendentes.sort() };
}
