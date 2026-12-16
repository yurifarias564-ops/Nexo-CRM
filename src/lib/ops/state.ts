// Regras puras de estado da Central (testadas em tests/unit.test.ts).
// Quem pede uma ação é a Central (clique do dono); quem executa é um workflow na main, que
// antes pergunta à Central (portão OIDC). O portão só libera o que foi pedido, há pouco tempo, uma vez.

export const PUBLISH_WINDOW_MS = 30 * 60_000;     // pedido de publicação vale 30 min
export const INVESTIGATE_WINDOW_MS = 60 * 60_000; // investigação na fila vale 1 h
export const ROLLBACK_CONFIRM_MS = 15 * 60_000;   // segunda confirmação até 15 min após o pedido
export const ROLLBACK_GATE_MS = 30 * 60_000;      // workflow do rollback precisa começar até 30 min após a confirmação

export interface InvState {
  status: string;
  created_at: string;
  decision: string | null;
  tests_ok: boolean | null;
  tested_sha: string | null;
  pr_number: number | null;
  merged_sha: string | null;
  gh_run_id: number | string | null;
  publish_status: string | null;
  publish_requested_at: string | null;
  rollback_status: string | null;
  rollback_requested_at: string | null;
  rollback_confirmed_at: string | null;
}

export type Verdict = { ok: true } | { ok: false; reason: string };
const no = (reason: string): Verdict => ({ ok: false, reason });
const age = (iso: string | null, now: number) => (iso ? now - new Date(iso).getTime() : Infinity);
const SHA = /^[0-9a-f]{40}$/;

/** Portão do job "inicio" do ops-autofix: só uma vez, só investigação na fila recente. */
export function gateInvestigate(i: InvState, now: number): Verdict {
  if (i.status !== "na_fila") return no("investigação não está na fila");
  if (age(i.created_at, now) > INVESTIGATE_WINDOW_MS) return no("pedido de investigação expirado");
  return { ok: true };
}

/** O dono pode pedir a publicação? */
export function canRequestPublish(i: InvState, now: number = Date.now()): Verdict {
  if (i.status !== "concluida") return no("investigação não concluída");
  if (i.tests_ok !== true) return no("os testes não passaram");
  if (!i.tested_sha || !SHA.test(i.tested_sha) || !i.pr_number) return no("não há commit testado com PR");
  if (i.decision) return no("esta correção já foi decidida");
  // Pedido que nenhum workflow pegou em 30 min pode ser refeito. "em_andamento" nunca: o workflow pode
  // estar no meio do merge, e um segundo pedido deixaria a Central com um estado diferente do GitHub.
  if (i.publish_status === "pendente" && age(i.publish_requested_at, now) <= PUBLISH_WINDOW_MS) return no("a publicação já foi pedida e está aguardando o GitHub");
  if (i.publish_status === "em_andamento") return no("o GitHub está publicando esta correção");
  if (i.publish_status && !["falhou", "pendente"].includes(i.publish_status)) return no("esta correção não pode mais ser publicada");
  return { ok: true };
}

/** Portão do ops-publicar (acao=publicar): pedido pendente e recente. */
export function gatePublish(i: InvState, now: number): Verdict {
  const base = canRequestPublish({ ...i, publish_status: null });
  if (!base.ok) return base;
  if (i.publish_status !== "pendente") return no("não há pedido de publicação pendente");
  if (age(i.publish_requested_at, now) > PUBLISH_WINDOW_MS) return no("pedido de publicação expirado");
  return { ok: true };
}

/** Portão do ops-publicar (acao=fechar): só fecha PR de correção rejeitada. */
export function gateClose(i: InvState): Verdict {
  if (i.publish_status !== "fechar" || !i.pr_number) return no("não há PR para fechar");
  return { ok: true };
}

/** Primeiro clique do rollback: "Solicitar reversão". */
export function canRequestRollback(i: InvState): Verdict {
  if (i.decision !== "aprovada" || !i.merged_sha || !SHA.test(i.merged_sha)) return no("só dá para reverter uma correção publicada");
  if (i.rollback_status && !["falhou", "cancelado"].includes(i.rollback_status)) return no("já existe uma reversão pedida ou feita");
  return { ok: true };
}

/** Segundo clique: "Confirmar publicação da reversão" (até 15 min depois do primeiro). */
export function canConfirmRollback(i: InvState, now: number): Verdict {
  if (i.rollback_status !== "aguardando_confirmacao") return no("não há reversão aguardando confirmação");
  if (age(i.rollback_requested_at, now) > ROLLBACK_CONFIRM_MS) return no("a solicitação expirou (15 min): peça a reversão de novo");
  if (i.decision !== "aprovada" || !i.merged_sha) return no("a correção não está publicada");
  return { ok: true };
}

/** Portão do ops-rollback: só depois da segunda confirmação, e recente. */
export function gateRollback(i: InvState, now: number): Verdict {
  if (i.rollback_status !== "confirmado") return no("reversão não confirmada pelo dono");
  if (age(i.rollback_confirmed_at, now) > ROLLBACK_GATE_MS) return no("confirmação de reversão expirada");
  if (!i.merged_sha || !SHA.test(i.merged_sha)) return no("commit publicado inválido");
  return { ok: true };
}

/** Lista exata de arquivos: o workflow compara com o PR antes do merge. */
export const sameFiles = (a: string[], b: string[]) => [...a].sort().join("\n") === [...b].sort().join("\n");
