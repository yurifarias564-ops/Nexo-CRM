// Auditoria 9 (A9-06) e 10 (A10-06): conecta como o superusuário pelo socket privado (peer: o único caminho que o pg_hba
// permite para ele), roda preparar.sql e define a senha aleatória de "migracao" (de PGTESTE_SENHA; nunca impressa).
// Uso: PGTESTE_SENHA=<64 hex> node preparar.mjs <módulo pg> <pasta do socket> <porta> <superusuário>
import { readFileSync } from "node:fs";
const [mod, socket, porta, superusuario] = process.argv.slice(2);
const senha = process.env.PGTESTE_SENHA ?? "";
if (!/^[0-9a-f]{64}$/.test(senha)) throw new Error("PGTESTE_SENHA precisa ser 64 caracteres hexadecimais");
if (!/^[a-z_][a-z0-9_-]*$/.test(superusuario ?? "")) throw new Error("superusuário com nome inesperado");
const pg = (await import(mod)).default;
const c = new pg.Client({ host: socket, port: Number(porta), user: superusuario, database: "postgres" });
await c.connect();
// um comando por vez (CREATE DATABASE não roda dentro de um bloco de transação)
const sql = readFileSync(new URL("./preparar.sql", import.meta.url), "utf8").replace(/--[^\n]*/g, "");
for (const cmd of sql.split(";").map((x) => x.trim()).filter(Boolean)) await c.query(cmd);
await c.query(`alter role migracao password '${senha}'`);   // só [0-9a-f]: conferido acima
await c.end();
