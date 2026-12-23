// Auditoria 9 (A9-06): conecta como o superusuário pelo socket local (o único caminho que o pg_hba permite para ele) e
// roda preparar.sql. Uso: node preparar.mjs <módulo pg> <pasta do socket> <porta>
import { readFileSync } from "node:fs";
const [mod, socket, porta] = process.argv.slice(2);
const pg = (await import(mod)).default;
const c = new pg.Client({ host: socket, port: Number(porta), user: "postgres", database: "postgres" });
await c.connect();
// um comando por vez (CREATE DATABASE não roda dentro de um bloco de transação)
const sql = readFileSync(new URL("./preparar.sql", import.meta.url), "utf8").replace(/--[^\n]*/g, "");
for (const cmd of sql.split(";").map((x) => x.trim()).filter(Boolean)) await c.query(cmd);
await c.end();
