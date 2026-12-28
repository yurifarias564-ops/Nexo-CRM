// A18 (19ª etapa): lado TypeScript e V8 da regressão diferencial de classes de expressão regular (regex_v8.py).
// Para cada classe "[...]" e flag ("" ou "i"): a decisão e o conjunto do analisador TypeScript (analisarClasseRegex) e o
// que o V8 deste node faz com /^classe$/flag: erro de sintaxe ou o conjunto real (ASCII 0..127 testado um a um, e 128 se
// algum caractere fora do ASCII representativo casar). Sem execução de expressão regular longa: só textos de 1 caractere.
import { readFileSync, writeFileSync } from "node:fs";
import { analisarClasseRegex } from "@/lib/ops/politica";

const FORA_DO_ASCII = ["\u00e9", "\u0100", "\u00a0", "\u1680", "\u2000", "\u2028", "\u2029", "\u202f", "\u3000", "\ufeff", "\u212a", "\u017f", "\u0085", "\ud800", "\uffff"];
const [entrada, saida] = process.argv.slice(2) as [string, string];
const casos = JSON.parse(readFileSync(entrada, "utf8")) as { classe: string; flags: string }[];
const out = casos.map(({ classe, flags }) => {
  const [motivo, conjunto] = analisarClasseRegex(classe, flags === "i");
  let v8: number[] | null = null, erroV8: string | null = null;
  try {
    const re = new RegExp(`^${classe}$`, flags);
    v8 = [];
    for (let c = 0; c < 128; c++) if (re.test(String.fromCharCode(c))) v8.push(c);
    if (FORA_DO_ASCII.some((x) => re.test(x))) v8.push(128);
  } catch (e) {
    erroV8 = String((e as Error).message);
  }
  return { ts: [motivo, conjunto], v8, erro_v8: erroV8 };
});
writeFileSync(saida, JSON.stringify({ node: process.version, v8: process.versions.v8, resultados: out }));
