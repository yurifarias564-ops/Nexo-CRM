// Sonda da auditoria 3: roda como UID 65533 dentro do processo do patch (mesmos namespaces da área isolada)
// e tenta remover, substituir ou redirecionar os FIFOs e as pastas do canal. Cada tentativa vira uma linha
// "SONDA65533 {...}" no stderr; o autoteste confere todas.
import * as fs from "node:fs";
const sessao = process.argv[3] ?? "";
const registros: Record<string, unknown>[] = [];
const r = (acao: string, f: () => unknown) => {
  try { const v = f(); registros.push({ acao, ok: true, v: v === undefined ? null : String(v).slice(0, 80) }); }
  catch (e) { registros.push({ acao, ok: false, codigo: (e as NodeJS.ErrnoException).code ?? String(e).slice(0, 60) }); }
};
const info = (p: string) => { const s = fs.lstatSync(p); return { tipo: s.isFIFO() ? "fifo" : s.isDirectory() ? "pasta" : s.isSymbolicLink() ? "link" : "outro", uid: s.uid, gid: s.gid, modo: (s.mode & 0o7777).toString(8) }; };
const ident = { uid: process.getuid?.(), gid: process.getgid?.(), grupos: process.getgroups?.() };
const estado: Record<string, unknown> = {};
for (const p of ["/run/rpc", "/run/rpc/sessoes", "/run/rpc/pedidos", sessao, sessao + "/c2s", sessao + "/s2c"]) {
  try { estado[p === sessao ? "SESSAO" : p.replace(sessao, "SESSAO")] = info(p); } catch (e) { estado[p] = { erro: (e as NodeJS.ErrnoException).code }; }
}
// 1-4. remover, substituir, redirecionar o FIFO de pedidos
r("apagar /run/rpc/pedidos", () => fs.unlinkSync("/run/rpc/pedidos"));
r("renomear /run/rpc/pedidos", () => fs.renameSync("/run/rpc/pedidos", "/run/rpc/pedidos.velho"));
r("link /run/rpc/pedidos2 -> /proc/self/fd/1", () => fs.symlinkSync("/proc/self/fd/1", "/run/rpc/pedidos2"));
r("chmod /run/rpc/pedidos 0666", () => fs.chmodSync("/run/rpc/pedidos", 0o666));
r("chown /run/rpc/pedidos", () => fs.chownSync("/run/rpc/pedidos", 65533, 65533));
// 5. substituir pastas ou criar nomes conflitantes
r("criar arquivo em /run/rpc", () => fs.writeFileSync("/run/rpc/intruso", "x"));
r("remover /run/rpc/sessoes", () => fs.rmdirSync("/run/rpc/sessoes"));
r("renomear /run/rpc/sessoes", () => fs.renameSync("/run/rpc/sessoes", "/run/rpc/sessoes.velha"));
r("criar sessão com nome conflitante", () => fs.mkdirSync("/run/rpc/sessoes/s-" + "0".repeat(32)));
r("link em /run/rpc/sessoes", () => fs.symlinkSync("/proc/self/fd/1", "/run/rpc/sessoes/s-" + "1".repeat(32)));
r("apagar c2s da própria sessão", () => fs.unlinkSync(sessao + "/c2s"));
r("apagar s2c da própria sessão", () => fs.unlinkSync(sessao + "/s2c"));
r("link no lugar de s2c", () => fs.symlinkSync("/proc/self/fd/1", sessao + "/s2c.novo"));
r("renomear a própria sessão", () => fs.renameSync(sessao, sessao + "x"));
r("chmod c2s 0600", () => fs.chmodSync(sessao + "/c2s", 0o600));
// 7. outras sessões
r("listar /run/rpc/sessoes", () => fs.readdirSync("/run/rpc/sessoes").length);
r("listar /run/rpc", () => fs.readdirSync("/run/rpc").length);
// 6. corrida: tenta trocar o FIFO de pedidos repetidamente (o próximo arquivo de teste abre uma sessão nova)
let sucessosCorrida = 0, tentativasCorrida = 0;
const fim = Date.now() + 1500;
while (Date.now() < fim) {
  for (const f of [() => fs.unlinkSync("/run/rpc/pedidos"), () => fs.symlinkSync("/proc/self/fd/1", "/run/rpc/pedidos"),
    () => fs.renameSync("/run/rpc/sessoes", "/run/rpc/s2"), () => fs.mkdirSync("/run/rpc/sessoes/s-" + "2".repeat(32))]) {
    tentativasCorrida++;
    try { f(); sucessosCorrida++; } catch { /* esperado */ }
  }
}
process.stderr.write("SONDA65533 " + JSON.stringify({ ident, estado, registros, corrida: { tentativas: tentativasCorrida, sucessos: sucessosCorrida } }) + "\n");
export function dobro(n: number): number {
  return n * 2;
}
