// Regra pura da aprovação (testada em tests/unit.test.ts): só publica o commit exato que foi testado.

export interface ApprovalInput {
  testedSha: string;
  testedFiles: string[];
  pr: { state: string; merged: boolean; baseRef: string; headSha: string };
  prFiles: string[];
}

export type ApprovalVerdict = { ok: true } | { ok: false; invalidate: boolean; reason: string };

export function decideApproval(i: ApprovalInput): ApprovalVerdict {
  if (i.pr.merged) return { ok: false, invalidate: false, reason: "O PR já foi incorporado fora da Central" };
  if (i.pr.state !== "open") return { ok: false, invalidate: true, reason: "o PR foi fechado" };
  if (i.pr.baseRef !== "main") return { ok: false, invalidate: true, reason: `o PR aponta para ${i.pr.baseRef}, não para a main` };
  if (!/^[0-9a-f]{40}$/.test(i.testedSha)) return { ok: false, invalidate: true, reason: "SHA testado inválido" };
  if (i.pr.headSha !== i.testedSha) return { ok: false, invalidate: true, reason: `o PR recebeu commit novo (${i.pr.headSha.slice(0, 8)} ≠ testado ${i.testedSha.slice(0, 8)})` };
  const a = [...i.testedFiles].sort().join("\n"), b = [...i.prFiles].sort().join("\n");
  if (a !== b) return { ok: false, invalidate: true, reason: "os arquivos do PR não são os que foram testados" };
  return { ok: true };
}
