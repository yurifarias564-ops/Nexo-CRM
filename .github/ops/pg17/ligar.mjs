// Auditoria 12 (A10-11): substitui o postinstall do @embedded-postgres/linux-x64 (npm ci --ignore-scripts: nenhum
// script de dependência roda com o usuário do runner, que tem sudo). Recria os links das bibliotecas listados em
// native/pg-symlinks.json do próprio pacote (conteúdo conferido pelo sha512 do lockfile), recusando qualquer link
// cujo alvo ou destino saia da pasta native/. Uso: node ligar.mjs <pasta do pacote @embedded-postgres/linux-x64>
import fs from "node:fs";
import path from "node:path";

const pacote = path.resolve(process.argv[2] ?? "");
const native = path.join(pacote, "native");
const lista = JSON.parse(fs.readFileSync(path.join(native, "pg-symlinks.json"), "utf8"));
const dentro = (p) => p === native || p.startsWith(native + path.sep);
let n = 0;
for (const { source, target } of lista) {
  const origem = path.resolve(pacote, source), destino = path.resolve(pacote, target);
  if (!dentro(origem) || !dentro(destino)) throw new Error(`link fora de native/: ${source} → ${target}`);
  if (!fs.existsSync(origem)) throw new Error(`alvo do link não existe: ${source}`);
  // a pasta onde o link é criado e o alvo, já resolvidos (links no caminho), também precisam ficar dentro de native/
  const nativeReal = fs.realpathSync(native);
  const dentroReal = (p) => p === nativeReal || p.startsWith(nativeReal + path.sep);
  if (!dentroReal(fs.realpathSync(path.dirname(destino))) || !dentroReal(fs.realpathSync(origem)))
    throw new Error(`link que sai de native/ por um link no caminho: ${source} → ${target}`);
  const rel = path.relative(path.dirname(destino), origem);
  if (fs.existsSync(destino) || fs.lstatSync(destino, { throwIfNoEntry: false })) {
    if (fs.lstatSync(destino).isSymbolicLink() && fs.readlinkSync(destino) === rel) continue;
    throw new Error(`destino já existe e não é o link esperado: ${target}`);
  }
  fs.symlinkSync(rel, destino);
  n++;
}
console.log(`links das bibliotecas do PostgreSQL: ${n} criados, ${lista.length} conferidos`);
