// Adaptador mínimo do cliente Supabase sobre o PGlite, só para os testes da memória: traduz
// from().insert/update/select, filtros eq/is, order, single e rpc() em SQL, executado com o papel
// do usuário (authenticated + auth.uid) ou do servidor (service_role). As políticas de RLS e os
// gatilhos do banco valem de verdade. Não é um cliente completo.
import type { SupabaseClient } from "@supabase/supabase-js";

type Db = {
  exec(sql: string): Promise<unknown>;
  query<T = Record<string, unknown>>(sql: string, params?: unknown[]): Promise<{ rows: T[] }>;
};
type Resp = { data: unknown; error: { message: string; code?: string } | null };

// Colunas text[] vão como lista do PostgreSQL; todo o resto que é objeto ou lista vai como JSON (jsonb),
// como faria o PostgREST.
const LISTAS_DE_TEXTO = new Set(["artefatos", "etiquetas"]);
const valor = (v: unknown, coluna = "") =>
  v !== null && typeof v === "object" && !(Array.isArray(v) && LISTAS_DE_TEXTO.has(coluna)) ? JSON.stringify(v) : v;
const ident = (s: string) => {
  if (!/^[a-z_][a-z0-9_]*$/.test(s)) throw new Error(`identificador inválido: ${s}`);
  return `"${s}"`;
};

export function criarCliente(db: Db, usuario: string | "servico" | "anonimo"): SupabaseClient {
  const rodar = async (sql: string, params: unknown[]): Promise<Resp> => {
    await db.exec("reset role");
    await db.query("select set_config('request.jwt.claim.sub', $1, false)", [usuario === "servico" || usuario === "anonimo" ? "" : usuario]);
    await db.exec(usuario === "servico" ? "set role service_role" : usuario === "anonimo" ? "set role anon" : "set role authenticated");
    try {
      const r = await db.query(sql, params);
      return { data: r.rows, error: null };
    } catch (e) {
      const err = e as { message: string; code?: string };
      return { data: null, error: { message: err.message, code: err.code } };
    } finally {
      await db.exec("reset role");
    }
  };

  const from = (tabela: string) => {
    let op: "select" | "insert" | "update" = "select";
    let colunas = "*";
    let dados: Record<string, unknown> = {};
    const filtros: [string, string, unknown][] = [];
    let ordem: string | null = null;
    let unico = false;
    let retornar = false;
    const b = {
      select(c = "*") { if (op === "select") colunas = c; else retornar = true; colunas = c; return b; },
      insert(d: Record<string, unknown>) { op = "insert"; dados = d; return b; },
      update(d: Record<string, unknown>) { op = "update"; dados = d; return b; },
      eq(c: string, v: unknown) { filtros.push([c, "=", v]); return b; },
      is(c: string, v: null) { filtros.push([c, "is", v]); return b; },
      order(c: string) { ordem = c; return b; },
      single() { unico = true; return b; },
      then(ok: (r: Resp) => unknown, erro?: (e: unknown) => unknown) {
        const params: unknown[] = [];
        const p = (v: unknown, coluna = "") => { params.push(valor(v, coluna)); return `$${params.length}`; };
        const onde = filtros.length
          ? " where " + filtros.map(([c, o, v]) => (o === "is" ? `${ident(c)} is null` : `${ident(c)} = ${p(v)}`)).join(" and ") : "";
        const cols = colunas === "*" ? "*" : colunas.split(",").map((c) => ident(c.trim())).join(", ");
        let sql: string;
        if (op === "insert") {
          const ks = Object.keys(dados);
          sql = `insert into public.${ident(tabela)} (${ks.map(ident).join(", ")}) values (${ks.map((k) => p(dados[k], k)).join(", ")})` +
            (retornar ? ` returning ${cols}` : "");
        } else if (op === "update") {
          const ks = Object.keys(dados);
          sql = `update public.${ident(tabela)} set ${ks.map((k) => `${ident(k)} = ${p(dados[k], k)}`).join(", ")}${onde}` +
            (retornar ? ` returning ${cols}` : "");
        } else {
          sql = `select ${cols} from public.${ident(tabela)}${onde}${ordem ? ` order by ${ident(ordem)}` : ""}`;
        }
        return rodar(sql, params).then((r) => {
          if (r.error || !unico) return r;
          const linhas = r.data as unknown[];
          return linhas.length === 1 ? { data: linhas[0], error: null } : { data: null, error: { message: `esperava 1 linha, veio ${linhas.length}` } };
        }).then(ok, erro);
      },
    };
    return b;
  };

  const rpc = (nome: string, args: Record<string, unknown>) => {
    const ks = Object.keys(args);
    const params = ks.map((k) => valor(args[k]));
    return rodar(`select * from public.${ident(nome)}(${ks.map((k, i) => `${ident(k)} => $${i + 1}`).join(", ")})`, params);
  };

  return { from, rpc } as unknown as SupabaseClient;
}
