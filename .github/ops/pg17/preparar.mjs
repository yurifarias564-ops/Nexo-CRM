// Auditoria 9 (A9-06), 10 (A10-06) e 13ª etapa (A12-07, A12-08): conecta como o superusuário pelo socket privado (peer:
// o único caminho que o pg_hba permite para ele), roda preparar.sql e define a senha aleatória de "migracao".
// A senha chega pela ENTRADA PADRÃO (não pelo ambiente: /proc/<pid>/environ de um processo é legível pelo mesmo
// usuário). Imprime só {versao, dados}: a versão do servidor e a pasta de dados, para quem chamou conferir a instância.
// Uso: printf %s "$SENHA" | node preparar.mjs <módulo pg> <pasta do socket> <porta> <superusuário>
import { readFileSync } from "node:fs";
const [mod, socket, porta, superusuario] = process.argv.slice(2);
const senha = readFileSync(0, "utf8");
if (!/^[0-9a-f]{64}$/.test(senha)) throw new Error("a senha (entrada padrão) precisa ser 64 caracteres hexadecimais");
if (!/^[a-z_][a-z0-9_-]*$/.test(superusuario ?? "")) throw new Error("superusuário com nome inesperado");
if (!/^[0-9]+$/.test(porta ?? "")) throw new Error("porta inválida");
const pg = (await import(mod)).default;
const c = new pg.Client({ host: socket, port: Number(porta), user: superusuario, database: "postgres" });
await c.connect();
// um comando por vez (CREATE DATABASE não roda dentro de um bloco de transação)
const sql = readFileSync(new URL("./preparar.sql", import.meta.url), "utf8").replace(/--[^\n]*/g, "");
for (const cmd of sql.split(";").map((x) => x.trim()).filter(Boolean)) await c.query(cmd);
await c.query(`alter role migracao password '${senha}'`);   // só [0-9a-f]: conferido acima
const versao = (await c.query("show server_version")).rows[0].server_version;
const dados = (await c.query("show data_directory")).rows[0].data_directory;
await c.end();
process.stdout.write(JSON.stringify({ versao, dados }));
