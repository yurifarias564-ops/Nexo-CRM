// Testes GUARDIÕES (área protegida: o agente nunca altera, e a validação sempre roda a versão da main).
// Fiscalizam o que impede o agente de mexer na própria segurança e de vazar para a produção:
// isolamento de ambientes (URLs e Supabase) e a Central de Autonomia (classificação, aprovação
// presa ao SHA, portão de uso único, rollback, OIDC, política de confiança).
// Rodar: npm run test:guardioes
import { test } from "node:test";
import assert from "node:assert/strict";
import { SupabaseConfigError, foraDeProduction, supabaseAnonKey, supabaseUrl } from "@/lib/supabase/config";
import { AppUrlConfigError, resolveAppUrl } from "@/lib/app-url";
import { appUrl } from "@/lib/env";
import { inboundUrl, olxRedirect } from "@/lib/portals";
import { igRedirectUri } from "@/lib/instagram";
import { webhookUrl as asaasLojaWebhookUrl } from "@/lib/payments/asaas-store";
import { shareUrl } from "@/lib/team-server/share";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

/** Arquivos rastreados pelo git. Na área isolada do executor não há git: a lista chega pronta (PARIDADE_JSON). */
function arquivosRastreados(): string[] {
  const pronto = process.env.PARIDADE_JSON;
  if (pronto) return (JSON.parse(readFileSync(pronto, "utf8")) as { rastreados: string[] }).rastreados;
  return execFileSync("git", ["ls-files", "-z"], { encoding: "utf8" }).split("\0").filter(Boolean);
}

test("supabase: sem valor padrão de produção — falta de variável é erro claro, sem mostrar valores", () => {
  const antes = { url: process.env.NEXT_PUBLIC_SUPABASE_URL, key: process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY };
  try {
    delete process.env.NEXT_PUBLIC_SUPABASE_URL;
    delete process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;
    assert.throws(() => supabaseUrl(), (e: unknown) => e instanceof SupabaseConfigError && /NEXT_PUBLIC_SUPABASE_URL/.test((e as Error).message));
    assert.throws(() => supabaseAnonKey(), (e: unknown) => e instanceof SupabaseConfigError && /NEXT_PUBLIC_SUPABASE_ANON_KEY/.test((e as Error).message));
    process.env.NEXT_PUBLIC_SUPABASE_URL = "   ";
    assert.throws(() => supabaseUrl(), SupabaseConfigError);
    process.env.NEXT_PUBLIC_SUPABASE_URL = "http://inseguro.exemplo.test";
    assert.throws(() => supabaseUrl(), (e: unknown) => e instanceof SupabaseConfigError && !(e as Error).message.includes("inseguro"));
    process.env.NEXT_PUBLIC_SUPABASE_URL = "nao-e-url";
    assert.throws(() => supabaseUrl(), (e: unknown) => e instanceof SupabaseConfigError && !(e as Error).message.includes("nao-e-url"));
    process.env.NEXT_PUBLIC_SUPABASE_URL = "https://projeto-de-teste.supabase.co/";
    process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY = "chave-publica-de-teste";
    assert.equal(supabaseUrl(), "https://projeto-de-teste.supabase.co");
    assert.equal(supabaseAnonKey(), "chave-publica-de-teste");
  } finally {
    if (antes.url === undefined) delete process.env.NEXT_PUBLIC_SUPABASE_URL; else process.env.NEXT_PUBLIC_SUPABASE_URL = antes.url;
    if (antes.key === undefined) delete process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY; else process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY = antes.key;
  }
});

// ---------------------------------------------------------------------------------------------
// Isolamento de ambientes: nenhum link pode apontar para produção fora de Production.
// Domínios e projetos abaixo são fictícios (exceto o identificador do banco de produção, usado
// só para provar que ele é RECUSADO fora de Production; nenhuma credencial é usada).
// ---------------------------------------------------------------------------------------------

const PROD_FICT = "nexo-producao-ficticia.vercel.app";
const VARS_AMBIENTE = ["VERCEL", "VERCEL_ENV", "VERCEL_URL", "VERCEL_PROJECT_PRODUCTION_URL", "NEXT_PUBLIC_APP_URL", "NEXT_PUBLIC_SUPABASE_URL"] as const;

function comAmbiente(vars: Partial<Record<(typeof VARS_AMBIENTE)[number], string>>, fn: () => void) {
  const antes = Object.fromEntries(VARS_AMBIENTE.map((k) => [k, process.env[k]]));
  try {
    for (const k of VARS_AMBIENTE) delete process.env[k];
    for (const [k, v] of Object.entries(vars)) process.env[k] = v;
    fn();
  } finally {
    for (const k of VARS_AMBIENTE) {
      if (antes[k] === undefined) delete process.env[k]; else process.env[k] = antes[k];
    }
  }
}

const erroDeUrl = (e: unknown) => e instanceof AppUrlConfigError && /NEXT_PUBLIC_APP_URL/.test((e as Error).message);

test("app-url: Production mantém o funcionamento atual (domínio informado pela Vercel ou NEXT_PUBLIC_APP_URL)", () => {
  // Hoje a Production não tem NEXT_PUBLIC_APP_URL: continua usando o domínio que a Vercel informa
  assert.equal(resolveAppUrl({ VERCEL: "1", VERCEL_ENV: "production", VERCEL_PROJECT_PRODUCTION_URL: PROD_FICT, VERCEL_URL: "deploy-123.vercel.app" }), `https://${PROD_FICT}`);
  // Se a variável explícita existir, ela vence (sem barra no fim)
  assert.equal(resolveAppUrl({ VERCEL: "1", VERCEL_ENV: "production", VERCEL_PROJECT_PRODUCTION_URL: PROD_FICT, NEXT_PUBLIC_APP_URL: "https://app.exemplo-ficticio.com.br/" }), "https://app.exemplo-ficticio.com.br");
  // Production sem nada configurado: erro explícito
  assert.throws(() => resolveAppUrl({ VERCEL: "1", VERCEL_ENV: "production" }), erroDeUrl);
  // Production também exige https
  assert.throws(() => resolveAppUrl({ VERCEL: "1", VERCEL_ENV: "production", NEXT_PUBLIC_APP_URL: "http://app.exemplo-ficticio.com.br" }), AppUrlConfigError);
});

test("app-url: Preview sem NEXT_PUBLIC_APP_URL dá erro — nunca cai no domínio de produção nem no da prévia", () => {
  assert.throws(
    () => resolveAppUrl({ VERCEL: "1", VERCEL_ENV: "preview", VERCEL_PROJECT_PRODUCTION_URL: PROD_FICT, VERCEL_URL: "nexo-git-x-ficticio.vercel.app" }),
    (e: unknown) => erroDeUrl(e) && /preview/.test((e as Error).message) && !(e as Error).message.includes(PROD_FICT),
  );
  assert.throws(() => resolveAppUrl({ VERCEL: "1", VERCEL_ENV: "development", VERCEL_PROJECT_PRODUCTION_URL: PROD_FICT }), erroDeUrl);
  assert.throws(() => resolveAppUrl({ VERCEL: "1", VERCEL_ENV: "preview", NEXT_PUBLIC_APP_URL: "   " }), erroDeUrl);
});

test("app-url: Preview recusa NEXT_PUBLIC_APP_URL igual ao domínio de produção", () => {
  for (const v of [`https://${PROD_FICT}`, `https://${PROD_FICT.toUpperCase()}/`]) {
    assert.throws(
      () => resolveAppUrl({ VERCEL: "1", VERCEL_ENV: "preview", VERCEL_PROJECT_PRODUCTION_URL: PROD_FICT, NEXT_PUBLIC_APP_URL: v }),
      (e: unknown) => e instanceof AppUrlConfigError && /produção/.test((e as Error).message),
    );
  }
  // O endereço do próprio Staging é aceito
  assert.equal(
    resolveAppUrl({ VERCEL: "1", VERCEL_ENV: "preview", VERCEL_PROJECT_PRODUCTION_URL: PROD_FICT, NEXT_PUBLIC_APP_URL: "https://nexo-git-staging-ficticio.vercel.app" }),
    "https://nexo-git-staging-ficticio.vercel.app",
  );
});

test("app-url: valida o formato e só aceita http para localhost na máquina local", () => {
  assert.equal(resolveAppUrl({ NEXT_PUBLIC_APP_URL: "http://localhost:3000" }), "http://localhost:3000");
  assert.throws(() => resolveAppUrl({}), (e: unknown) => erroDeUrl(e) && /local/.test((e as Error).message));
  assert.throws(() => resolveAppUrl({ VERCEL: "1", VERCEL_ENV: "preview", NEXT_PUBLIC_APP_URL: "http://localhost:3000" }), AppUrlConfigError);
  for (const ruim of ["http://staging.exemplo-ficticio.com", "staging.exemplo-ficticio.com", "https://staging.exemplo-ficticio.com/app", "https://staging.exemplo-ficticio.com/?x=1", "https://u:s@staging.exemplo-ficticio.com", "ftp://staging.exemplo-ficticio.com"]) {
    assert.throws(() => resolveAppUrl({ VERCEL: "1", VERCEL_ENV: "preview", NEXT_PUBLIC_APP_URL: ruim }), AppUrlConfigError, ruim);
  }
  // Mensagens nunca mostram o valor configurado
  assert.throws(() => resolveAppUrl({ VERCEL: "1", VERCEL_ENV: "preview", NEXT_PUBLIC_APP_URL: "https://segredo-ficticio.com/caminho" }), (e: unknown) => !(e as Error).message.includes("segredo-ficticio"));
});

test("app-url: callbacks, convites, webhooks e links de WhatsApp usam o endereço do ambiente — e param se faltar", () => {
  const STAGING = "https://nexo-git-staging-ficticio.vercel.app";
  const links = () => [
    appUrl(),
    inboundUrl("tok-ficticio", "site"),
    olxRedirect(),
    igRedirectUri(),
    asaasLojaWebhookUrl("00000000-0000-0000-0000-000000000000"),
    shareUrl("tok-ficticio"),
    `${appUrl()}/auth/callback?next=/auth/reset`,
  ];
  comAmbiente({ VERCEL: "1", VERCEL_ENV: "preview", VERCEL_PROJECT_PRODUCTION_URL: PROD_FICT, NEXT_PUBLIC_APP_URL: STAGING }, () => {
    for (const l of links()) {
      assert.ok(l.startsWith(`${STAGING}`), l);
      assert.ok(!l.includes(PROD_FICT), l);
    }
  });
  comAmbiente({ VERCEL: "1", VERCEL_ENV: "preview", VERCEL_PROJECT_PRODUCTION_URL: PROD_FICT }, () => {
    assert.throws(() => appUrl(), AppUrlConfigError);
    assert.throws(() => shareUrl("tok-ficticio"), AppUrlConfigError);
    assert.throws(() => igRedirectUri(), AppUrlConfigError);
  });
  comAmbiente({ VERCEL: "1", VERCEL_ENV: "production", VERCEL_PROJECT_PRODUCTION_URL: PROD_FICT }, () => {
    assert.equal(shareUrl("t"), `https://${PROD_FICT}/c/t`);
  });
});

test("supabase: fora de Production o servidor recusa o banco de produção", () => {
  assert.equal(foraDeProduction({ VERCEL: "1", VERCEL_ENV: "production" }), false);
  assert.equal(foraDeProduction({ VERCEL: "1", VERCEL_ENV: "preview" }), true);
  assert.equal(foraDeProduction({ VERCEL: "1", VERCEL_ENV: "development" }), true);
  assert.equal(foraDeProduction({}), true);
  assert.equal(foraDeProduction({ VERCEL: "1" }), false);
  const PROD_DB = "https://dlakphxtrmqbvtdohuqp.supabase.co";
  comAmbiente({ VERCEL: "1", VERCEL_ENV: "preview", NEXT_PUBLIC_SUPABASE_URL: PROD_DB }, () => {
    assert.throws(() => supabaseUrl(), (e: unknown) => e instanceof SupabaseConfigError && /produção/.test((e as Error).message) && !(e as Error).message.includes("dlakphxtrmqbvtdohuqp"));
  });
  comAmbiente({ NEXT_PUBLIC_SUPABASE_URL: PROD_DB }, () => assert.throws(() => supabaseUrl(), SupabaseConfigError));
  comAmbiente({ VERCEL: "1", VERCEL_ENV: "production", NEXT_PUBLIC_SUPABASE_URL: PROD_DB }, () => assert.equal(supabaseUrl(), PROD_DB));
  comAmbiente({ VERCEL: "1", VERCEL_ENV: "preview", NEXT_PUBLIC_SUPABASE_URL: "https://staging-ficticio.supabase.co" }, () => assert.equal(supabaseUrl(), "https://staging-ficticio.supabase.co"));
});

test("isolamento: nenhum domínio de produção nem variável de domínio da Vercel fora de app-url.ts", () => {
  const arquivos: string[] = [];
  const andar = (d: string) => {
    for (const n of readdirSync(d)) {
      const p = join(d, n);
      if (statSync(p).isDirectory()) andar(p);
      else if (/\.(ts|tsx|js|mjs)$/.test(n)) arquivos.push(p);
    }
  };
  andar(join(process.cwd(), "src"));
  const proibidos = [/nexo-crm-jet\.vercel\.app/, /\bVERCEL_PROJECT_PRODUCTION_URL\b/, /\bVERCEL_URL\b/, /\bVERCEL_BRANCH_URL\b/];
  const achados = arquivos.flatMap((f) => {
    if (f.endsWith(join("src", "lib", "app-url.ts"))) return [];
    const txt = readFileSync(f, "utf8");
    return proibidos.filter((r) => r.test(txt)).map((r) => `${f.slice(process.cwd().length + 1)} → ${r.source}`);
  });
  assert.deepEqual(achados, []);
});

// ------------------------------------------------------------------------------------------
// Central de Autonomia
// ------------------------------------------------------------------------------------------
import { classifyFix, clip, fingerprint as opsFingerprint, grade as opsGrade, sanitize as opsSanitize, type DiffFile } from "@/lib/ops/shared";
import { POLITICA_SHA, analisarRede, zonaDoCaminho } from "@/lib/ops/politica";
import { execFileSync } from "node:child_process";

test("autonomia: tira dados de cliente e credenciais antes de gravar ou mandar para a IA", () => {
  const fake = ["sk", "ant", "oat01", "A".repeat(20)].join("-");
  const s = opsSanitize(`Falha ao enviar para 5585999998888 (ana@loja.com) CPF 123.456.789-09 Bearer abc.def.ghi https://x.com/a?token=VALORX&b=1 chave ${fake}`);
  assert.doesNotMatch(s, /5585999998888|ana@loja\.com|123\.456\.789-09|abc\.def\.ghi|VALORX|AAAAAAAAAAAAAAAA/);
  assert.match(s, /<telefone>.*<email>.*<cpf>.*Bearer \*\*\*.*token=\*\*\*/);
  assert.equal(opsSanitize("x".repeat(5000)).length, 1000);
});

test("autonomia: a mesma falha gera a mesma assinatura, mesmo com ids e números diferentes", () => {
  const a = opsFingerprint("zapi", "Timeout ao enviar mensagem 123 para lead 8a2b5f1e-1111-2222-3333-444455556666");
  const b = opsFingerprint("zapi", "Timeout ao enviar mensagem 987 para lead 0f0f0f0f-aaaa-bbbb-cccc-ddddeeeeffff");
  assert.equal(a, b);
  assert.notEqual(a, opsFingerprint("evolution", "Timeout ao enviar mensagem 123 para lead x"));
  assert.notEqual(a, opsFingerprint("zapi", "Canal desconectado"));
});

test("autonomia: nível da correção decidido pela política (proteção por padrão)", () => {
  const v = (path: string, nivel: number, extra: Partial<DiffFile> = {}): DiffFile => ({ path, added: 6, removed: 2, nivel, novo: false, ...extra });
  const t = v("tests/correcao-x.test.ts", 1, { added: 10, removed: 0, novo: true });
  const ok = { politicaSha: POLITICA_SHA };
  // Nível 1 só para a lista explícita (geo.ts) — e teste novo é nível 2, então a correção com teste fica no 2
  assert.equal(classifyFix([v("src/lib/geo.ts", 1), t], ok).level, 2);
  assert.equal(classifyFix([v("src/lib/geo.ts", 1)], ok).level, 2); // sem teste novo
  assert.equal(classifyFix([v("src/lib/hooks.ts", 1), t], ok).level, 2); // fora da lista do nível 1
  // Proteção por padrão: sem análise do validador, ou com outra versão da política → nível 3
  assert.equal(classifyFix([{ path: "src/lib/hooks.ts", added: 6, removed: 2 }, t], ok).level, 3);
  assert.equal(classifyFix([v("src/lib/hooks.ts", 1), t], { politicaSha: "0".repeat(64) }).level, 3);
  assert.equal(classifyFix([v("src/lib/hooks.ts", 1), t], { politicaSha: "" }).level, 3);
  // O nível do validador prevalece (ex.: o conteúdo usa a chave de serviço)
  assert.equal(classifyFix([v("src/lib/hooks.ts", 3, { motivos: ["usa a chave de serviço"] }), t], ok).level, 3);
  // Zonas: mesmo que o validador dissesse 1, área sensível ou proibida é 3
  for (const p of ["src/proxy.ts", "src/lib/auth.ts", "src/lib/app-url.ts", "src/lib/supabase/admin.ts", "src/lib/asaas.ts", "src/app/api/webhooks/asaas/route.ts",
    "src/lib/ops/monitor.ts", ".github/workflows/ci.yml", ".github/ops/politica.json", "package.json", "tests/seguranca/guardioes.test.ts", "README.md", "SRC/Proxy.ts"]) {
    assert.equal(classifyFix([v(p, 1), t], ok).level, 3, p);
  }
  // Rotas e integrações: no mínimo 2
  assert.equal(classifyFix([v("src/app/api/leads/route.ts", 1), t], ok).level, 2);
  assert.equal(classifyFix([v("src/lib/whatsapp/zapi.ts", 1), t], ok).level, 2);
  // Migrações
  const mig = (patch: string) => v("supabase/migrations/20990101000000_x.sql", 2, { novo: true, patch });
  assert.equal(classifyFix([mig("+alter table public.leads add column x text;"), t], ok).level, 2);
  assert.equal(classifyFix([mig("+drop table public.leads;"), t], ok).level, 3);
  assert.equal(classifyFix([mig("+delete from public.messages where 1=1;"), t], ok).level, 3);
  assert.equal(classifyFix([mig("+grant select on public.leads to anon;"), t], ok).level, 3);
  assert.equal(classifyFix([mig("+create function f() returns void language sql security definer as $$ select 1 $$;"), t], ok).level, 3);
  // Tamanho e testes
  assert.equal(classifyFix([v("src/lib/hooks.ts", 1, { added: 150, removed: 100 }), t], ok).level, 2);
  assert.equal(classifyFix([v("src/lib/hooks.ts", 1), v("tests/unit.test.ts", 3, { added: 0, removed: 8 })], ok).level, 3); // mexeu em teste existente
  assert.equal(classifyFix([], ok).level, 3);
});

test("política: TypeScript e Python classificam os mesmos caminhos e usam a mesma política (mesmo hash)", () => {
  const casos = JSON.parse(readFileSync(join(process.cwd(), "tests", "seguranca", "casos-politica.json"), "utf8")) as { path: string; zona: string }[];
  assert.ok(casos.length >= 30);
  for (const c of casos) assert.equal(zonaDoCaminho(c.path).nome, c.zona, c.path);
  const py = execFileSync("/usr/bin/python3", ["-I", "-B", "-X", "pycache_prefix=/dev/null/sem-bytecode", "-c", "import sys; sys.path.insert(0, '.github/ops'); import politica as p, json; pol = p.carregar(); print(p.sha_politica(pol)); print(json.dumps([p.zona(pol, c['path'])['nome'] for c in json.load(open('tests/seguranca/casos-politica.json'))]))"], { encoding: "utf8" }).trim().split("\n");
  assert.equal(py[0], POLITICA_SHA, "o hash da política precisa ser igual nos dois lados");
  assert.deepEqual(JSON.parse(py[1] ?? "[]"), casos.map((c) => c.zona));
});

test("política: proteção por padrão — todo arquivo do repositório cai numa zona e nada sensível fica no nível 1", () => {
  const rastreados = arquivosRastreados();
  const nivel1 = rastreados.filter((p) => zonaDoCaminho(p).nivel === 1 && !zonaDoCaminho(p).acao);
  // Nenhum arquivo de nível 1 usa a chave de serviço sem que o validador o veja (o inventário pega pelo conteúdo)
  for (const p of ["src/proxy.ts", "src/lib/auth.ts", "src/lib/access.ts", "src/lib/env.ts", "src/lib/app-url.ts", "src/lib/supabase/admin.ts"]) {
    assert.ok(!nivel1.includes(p), `${p} não pode estar numa zona de nível 1`);
  }
  for (const p of rastreados.filter((x) => /(^|\/)route\.ts$/.test(x))) assert.ok((zonaDoCaminho(p).nivel ?? 3) >= 2 || zonaDoCaminho(p).acao === "recusar", `rota ${p} no nível 1`);
  for (const p of rastreados.filter((x) => x.startsWith("tests/seguranca/") || x.startsWith(".github/"))) assert.equal(zonaDoCaminho(p).acao, "recusar", p);
});

test("autonomia: regras de checagem e corte de logs", () => {
  assert.equal(opsGrade(0, 1, 5), "ok");
  assert.equal(opsGrade(2, 1, 5), "warn");
  assert.equal(opsGrade(9, 1, 5), "fail");
  const c = clip(Array.from({ length: 50 }, (_, i) => `linha ${i} ${"x".repeat(900)}`));
  assert.equal(c.length, 20);
  assert.ok(c.every((l) => l.length <= 500));
});

// ------------------------------------------------------------------------------------------
// Central de Autonomia — segurança da aprovação e do retorno do GitHub
// ------------------------------------------------------------------------------------------
import { createHash, generateKeyPairSync, sign as signRsa } from "node:crypto";
import { decideApproval } from "@/lib/ops/approval";
import { verifyGithubOidc } from "@/lib/ops/oidc";

test("autonomia: aprovação só publica o commit exato que foi testado", () => {
  const sha = "a".repeat(40);
  const base = { testedSha: sha, testedFiles: ["src/lib/ensaio/ensaio.ts", "tests/unit.test.ts"], pr: { state: "open", merged: false, baseRef: "main", headSha: sha }, prFiles: ["tests/unit.test.ts", "src/lib/ensaio/ensaio.ts"] };
  assert.deepEqual(decideApproval(base), { ok: true });
  const moved = decideApproval({ ...base, pr: { ...base.pr, headSha: "b".repeat(40) } });
  assert.ok(!moved.ok && moved.invalidate && /commit novo/.test(moved.reason)); // commit novo no PR → invalida
  const extra = decideApproval({ ...base, prFiles: [...base.prFiles, "src/lib/auth.ts"] });
  assert.ok(!extra.ok && extra.invalidate); // arquivo a mais → invalida
  assert.ok(!decideApproval({ ...base, pr: { ...base.pr, baseRef: "dev" } }).ok);
  assert.ok(!decideApproval({ ...base, pr: { ...base.pr, state: "closed" } }).ok);
  const merged = decideApproval({ ...base, pr: { ...base.pr, merged: true } });
  assert.ok(!merged.ok && !merged.invalidate);
  assert.ok(!decideApproval({ ...base, testedSha: "xyz" }).ok);
});

test("autonomia: retorno do GitHub só vale com token OIDC do nosso workflow na main", async () => {
  const { privateKey, publicKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
  const jwk = { ...publicKey.export({ format: "jwk" }), kid: "k1", alg: "RS256", use: "sig" };
  const jwks = async () => ({ keys: [jwk] });
  const repo = "yurifarias564-ops/Nexo-CRM";
  const now = Date.now();
  const make = (over: Record<string, unknown> = {}, kid = "k1", key = privateKey) => {
    const h = Buffer.from(JSON.stringify({ alg: "RS256", kid, typ: "JWT" })).toString("base64url");
    const p = Buffer.from(JSON.stringify({
      iss: "https://token.actions.githubusercontent.com", aud: "nexo-ops", exp: Math.floor(now / 1000) + 300, iat: Math.floor(now / 1000),
      repository: repo, ref: "refs/heads/main", event_name: "workflow_dispatch",
      workflow_ref: `${repo}/.github/workflows/ops-autofix.yml@refs/heads/main`, run_id: "123", ...over,
    })).toString("base64url");
    return `${h}.${p}.${signRsa("RSA-SHA256", Buffer.from(`${h}.${p}`), key).toString("base64url")}`;
  };
  const expect = { repository: repo, workflowFile: "ops-autofix.yml" };
  assert.equal((await verifyGithubOidc(make(), expect, jwks, now)).run_id, "123");
  const bad = async (t: string, e = expect) => assert.rejects(() => verifyGithubOidc(t, e, jwks, now));
  await bad(make({ ref: "refs/heads/autofix/x" }));                       // workflow alterado numa branch
  await bad(make({ event_name: "pull_request" }));
  await bad(make({ event_name: "repository_dispatch" }));                // só workflow_dispatch (disparado pela Central)
  await bad(make({ event_name: "push" }));
  await bad(make({ workflow_ref: `${repo}/.github/workflows/ci.yml@refs/heads/main` }));
  await bad(make({ repository: "outro/repo" }));
  await bad(make({ aud: "outro" }));
  await bad(make({ exp: Math.floor(now / 1000) - 10 }));
  await bad(make({}, "k2"));                                              // chave desconhecida
  await bad(make({}, "k1", generateKeyPairSync("rsa", { modulusLength: 2048 }).privateKey)); // assinatura falsa
  const t = make(); await bad(t.slice(0, -4) + "AAAA");                   // adulterado
  await bad(make(), { repository: repo, workflowFile: "ops-rollback.yml" }); // rollback exige o workflow de rollback
  await bad(make(), { repository: repo, workflowFile: "ops-publicar.yml" }); // publicar exige o workflow de publicação
  const pub = make({ workflow_ref: `${repo}/.github/workflows/ops-publicar.yml@refs/heads/main` });
  assert.equal((await verifyGithubOidc(pub, { repository: repo, workflowFile: "ops-publicar.yml" }, jwks, now)).run_id, "123");
  await bad(make({ workflow_ref: `${repo}/.github/workflows/ops-publicar.yml@refs/heads/autofix/x` }), { repository: repo, workflowFile: "ops-publicar.yml" });
});

import {
  canConfirmRollback, canRequestPublish, canRequestRollback, gateClose, gateInvestigate, gatePublish, gateRollback, sameFiles, type InvState,
} from "@/lib/ops/state";
import { emergencyPhone, OpsConfigError, parseOpsSettings } from "@/lib/ops/config";

const invBase = (over: Partial<InvState> = {}): InvState => ({
  status: "concluida", created_at: new Date(Date.now() - 600_000).toISOString(), decision: null, tests_ok: true, tested_sha: "a".repeat(40),
  pr_number: 7, merged_sha: null, gh_run_id: 1, publish_status: null, publish_requested_at: null,
  rollback_status: null, rollback_requested_at: null, rollback_confirmed_at: null, ...over,
});

test("autonomia: portão da investigação libera uma vez e só pedido recente", () => {
  const now = Date.now();
  assert.ok(gateInvestigate(invBase({ status: "na_fila" }), now).ok);
  assert.ok(!gateInvestigate(invBase({ status: "rodando" }), now).ok);           // segunda execução com o mesmo ID
  assert.ok(!gateInvestigate(invBase({ status: "na_fila", created_at: new Date(now - 2 * 3600_000).toISOString() }), now).ok);
});

test("autonomia: publicação só com testes verdes, commit testado e pedido pendente recente", () => {
  const now = Date.now();
  assert.ok(canRequestPublish(invBase()).ok);
  assert.ok(!canRequestPublish(invBase({ tests_ok: false })).ok);
  assert.ok(!canRequestPublish(invBase({ tested_sha: null })).ok);
  assert.ok(!canRequestPublish(invBase({ tested_sha: "xyz" })).ok);
  assert.ok(!canRequestPublish(invBase({ pr_number: null })).ok);
  assert.ok(!canRequestPublish(invBase({ decision: "rejeitada" })).ok);
  assert.ok(!canRequestPublish(invBase({ status: "invalidada" })).ok);
  assert.ok(!canRequestPublish(invBase({ publish_status: "pendente", publish_requested_at: new Date(now - 60_000).toISOString() }), now).ok); // clique duplo
  assert.ok(canRequestPublish(invBase({ publish_status: "pendente", publish_requested_at: new Date(now - 3600_000).toISOString() }), now).ok); // ninguém pegou em 30 min
  assert.ok(!canRequestPublish(invBase({ publish_status: "em_andamento", publish_requested_at: new Date(now - 3600_000).toISOString() }), now).ok); // nunca no meio do merge
  assert.ok(!canRequestPublish(invBase({ publish_status: "publicada" })).ok);
  assert.ok(canRequestPublish(invBase({ publish_status: "falhou" })).ok);        // CI ainda rodando → pode pedir de novo
  const pend = { publish_status: "pendente", publish_requested_at: new Date(now - 60_000).toISOString() };
  assert.ok(gatePublish(invBase(pend), now).ok);
  assert.ok(!gatePublish(invBase({ ...pend, publish_status: "em_andamento" }), now).ok); // portão consumido
  assert.ok(!gatePublish(invBase({ ...pend, publish_requested_at: new Date(now - 3600_000).toISOString() }), now).ok);
  assert.ok(!gatePublish(invBase({ publish_status: null }), now).ok);           // workflow disparado sem pedido do dono
  assert.ok(!gatePublish(invBase({ ...pend, tests_ok: false }), now).ok);
  assert.ok(gateClose(invBase({ publish_status: "fechar" })).ok);
  assert.ok(!gateClose(invBase({ publish_status: "pendente" })).ok);
  assert.ok(sameFiles(["b", "a"], ["a", "b"]) && !sameFiles(["a"], ["a", "b"]));
});

test("autonomia: rollback exige dois cliques e a segunda confirmação expira", () => {
  const now = Date.now();
  const pub = { decision: "aprovada", merged_sha: "c".repeat(40) };
  assert.ok(canRequestRollback(invBase(pub)).ok);
  assert.ok(!canRequestRollback(invBase()).ok);                                  // não publicada
  assert.ok(!canRequestRollback(invBase({ ...pub, rollback_status: "aguardando_confirmacao" })).ok);
  assert.ok(!canRequestRollback(invBase({ ...pub, rollback_status: "concluido" })).ok);
  assert.ok(canRequestRollback(invBase({ ...pub, rollback_status: "cancelado" })).ok);
  const asked = { ...pub, rollback_status: "aguardando_confirmacao", rollback_requested_at: new Date(now - 60_000).toISOString() };
  assert.ok(canConfirmRollback(invBase(asked), now).ok);
  assert.ok(!canConfirmRollback(invBase({ ...pub, rollback_status: null }), now).ok);          // confirmar sem solicitar
  assert.ok(!canConfirmRollback(invBase({ ...asked, rollback_requested_at: new Date(now - 20 * 60_000).toISOString() }), now).ok);
  // O workflow de rollback só passa no portão depois da confirmação
  assert.ok(!gateRollback(invBase(asked), now).ok);                              // só solicitado: workflow não roda
  const conf = { ...pub, rollback_status: "confirmado", rollback_confirmed_at: new Date(now - 60_000).toISOString() };
  assert.ok(gateRollback(invBase(conf), now).ok);
  assert.ok(!gateRollback(invBase({ ...conf, rollback_status: "em_andamento" }), now).ok); // portão consumido
  assert.ok(!gateRollback(invBase({ ...conf, rollback_confirmed_at: new Date(now - 3600_000).toISOString() }), now).ok);
});

test("autonomia: configuração ilegível é erro explícito, nunca padrão silencioso", () => {
  const ok = { enabled: true, alert_phone: "5585999003908", alert_channel_id: null, auto_publish_level1: false, auto_publish_after: "2027-01-15T00:00:00Z", max_investigations_per_day: 5 };
  assert.equal(parseOpsSettings(ok).alert_phone, "5585999003908");
  assert.equal(parseOpsSettings({ ...ok, rehearsal_until: "2026-12-17T00:00:00Z" }).rehearsal_until, "2026-12-17T00:00:00Z");
  assert.equal(parseOpsSettings(ok).rehearsal_until, null);                    // banco antigo, sem a coluna nova: compatível
  assert.equal(parseOpsSettings({ ...ok, alert_phone: null }).alert_phone, null); // sem número: explícito, não inventado
  assert.throws(() => parseOpsSettings(null), OpsConfigError);                 // linha ausente
  assert.throws(() => parseOpsSettings({ ...ok, enabled: "sim" }), OpsConfigError);
  assert.throws(() => parseOpsSettings({ ...ok, alert_phone: "abc" }), OpsConfigError);
  assert.throws(() => parseOpsSettings({ ...ok, max_investigations_per_day: undefined }), OpsConfigError);
  assert.throws(() => parseOpsSettings({ ...ok, auto_publish_after: "ontem" }), OpsConfigError);
  assert.equal(emergencyPhone(undefined), null);                               // sem variável: sem rota (e isso é logado)
  assert.equal(emergencyPhone("+55 (85) 99900-3908"), "5585999003908");
  assert.equal(emergencyPhone("123"), null);
});

import { judgeToken, probeVerdict, TOKEN_PROBES } from "@/lib/ops/github";

test("autonomia: verificação real do token da Central exige só Actions", () => {
  const all = (st: Record<string, number>) => TOKEN_PROBES.map((p) => ({ key: p.key, label: p.label, status: st[p.key] ?? 0 }));
  const certo = { actions: 422, contents: 403, pulls: 403, statuses: 403, admin: 403, secrets: 403, variables: 404 };
  assert.ok(judgeToken(all(certo)).ok);
  assert.equal(probeVerdict({ method: "POST" }, 422), "permitido");
  assert.equal(probeVerdict({ method: "GET" }, 200), "permitido");
  assert.equal(probeVerdict({ method: "GET" }, 404), "negado");
  const comContents = judgeToken(all({ ...certo, contents: 422 }));
  assert.ok(!comContents.ok && /Contents/.test(comContents.problems.join()));
  assert.ok(!judgeToken(all({ ...certo, pulls: 422 })).ok);                 // Pull requests: write
  assert.ok(!judgeToken(all({ ...certo, admin: 200 })).ok);                 // Administration
  assert.ok(!judgeToken(all({ ...certo, secrets: 200 })).ok);
  assert.ok(!judgeToken(all({ ...certo, statuses: 422 })).ok);
  assert.ok(!judgeToken(all({ ...certo, actions: 403 })).ok);               // sem Actions o agente não dispara
  assert.ok(!judgeToken(all({ ...certo, actions: 401 })).ok);               // token inválido
  assert.ok(!judgeToken(all({ ...certo, contents: 500 })).ok);              // resposta inesperada não conta como "negado"
  assert.ok(!judgeToken(all({ ...certo, contents: 0 })).ok);                // rede falhou: inconclusivo
  // Nenhuma sonda tem corpo capaz de criar algo
  for (const p of TOKEN_PROBES.filter((x) => x.method === "POST")) assert.ok(p.key === "actions" ? /__sonda_permissao_inexistente__/.test(JSON.stringify(p.body)) : JSON.stringify(p.body) === "{}");
});

test("política: destino de rede — TypeScript segue o gabarito e dá exatamente o mesmo resultado que o Python", () => {
  const arq = join(process.cwd(), "tests", "seguranca", "casos-rede.json");
  const { conhecidos, casos } = JSON.parse(readFileSync(arq, "utf8")) as { conhecidos: string[]; casos: { nome: string; texto: string; nivel: number }[] };
  assert.ok(casos.length >= 20);
  const ts = casos.map((c) => analisarRede(c.texto, new Set(conhecidos)));
  for (const [i, c] of casos.entries()) assert.equal(Math.max(0, ...(ts[i] ?? []).map(([n]) => n)), c.nivel, c.nome);
  const py = execFileSync("/usr/bin/python3", ["-I", "-B", "-X", "pycache_prefix=/dev/null/sem-bytecode", "-c", "import sys, json; sys.path.insert(0, '.github/ops'); import politica as p; pol = p.carregar(); d = json.load(open(sys.argv[1])); print(json.dumps([p.analisar_rede(pol, c['texto'], set(d['conhecidos'])) for c in d['casos']], ensure_ascii=False))", arq], { encoding: "utf8" });
  assert.deepEqual(JSON.parse(py), ts, "Python e TypeScript precisam produzir os mesmos achados, na mesma ordem");
});

// ------------------------------------------------------------------------------------------
// PR #7: paridade completa Python × TypeScript (inventário, classificação, achados e ordem),
// gabaritos escritos à mão e lista explícita do nível 1.
// ------------------------------------------------------------------------------------------
import {
  analisarAutenticacao, analisarNavegador, classificarPatch, construirInventario, inelegibilidade, POLITICA, resumoInventario, verificarGramatica, type ArquivoDoPatch,
} from "@/lib/ops/politica";
import { isDeepStrictEqual } from "node:util";

interface SaidaPython {
  politica_sha: string;
  inventario: unknown;
  sintetico: unknown;
  sintetico_arquivos: Record<string, string>;
  cenarios: { nome: string; arquivos: ArquivoDoPatch[]; python: unknown[] }[];
  gabaritos: { rede: unknown[]; navegador: unknown[]; autenticacao: unknown[] };
}
let saidaPython: SaidaPython | null = null;
function python(): SaidaPython {
  // Gera os patches dos cenários com git e classifica com o motor Python (uma vez por execução)
  // Na área isolada do executor o repositório é somente leitura: a saída do motor Python chega pronta (PARIDADE_JSON)
  const pronto = process.env.PARIDADE_JSON;
  saidaPython ??= JSON.parse(pronto ? readFileSync(pronto, "utf8") : execFileSync("/usr/bin/python3", ["-I", "-B", "-X", "pycache_prefix=/dev/null/sem-bytecode", "tests/seguranca/paridade.py"], { encoding: "utf8", maxBuffer: 1 << 28 })) as SaidaPython;
  return saidaPython;
}
function inventarioDoRepositorio() {
  const arqs = arquivosRastreados();
  // Na área isolada os textos chegam prontos com a saída do Python (A10-03: com o patch da Central, os do commit-base),
  // assim como a data do commit-base (A12-03: teto das migrações)
  if (process.env.PARIDADE_JSON) {
    const py = python() as SaidaPython & { textos: Record<string, string>; data_base: number | null };
    return construirInventario(arqs, py.textos, py.data_base ?? undefined);
  }
  const dec = new TextDecoder("utf-8", { fatal: true });
  const textos: Record<string, string> = {};
  for (const p of arqs) if (p.startsWith("src/") && /\.(ts|tsx|js|mjs|cjs)$/.test(p)) { try { textos[p] = dec.decode(readFileSync(p)); } catch { /* não é texto */ } }
  return construirInventario(arqs, textos, Number(execFileSync("git", ["log", "-1", "--format=%ct", "HEAD"], { encoding: "utf8" }).trim()));
}
const maxNivel = (a: [number, string][]) => Math.max(0, ...a.map(([n]) => n));

test("paridade: mesmo hash da política e mesmo inventário (grafo de dependências) nos dois lados", () => {
  const py = python();
  assert.equal(py.politica_sha, POLITICA_SHA, "o hash da política precisa ser igual nos dois lados");
  const ts = resumoInventario(inventarioDoRepositorio()) as Record<string, unknown>;
  for (const [k, v] of Object.entries(py.inventario as Record<string, unknown>)) assert.ok(isDeepStrictEqual(ts[k], v), `inventário diferente em "${k}"`);
  assert.deepStrictEqual(ts, py.inventario);
});

test("inventário: aliases, reexportação, index, import dinâmico e cadeias transitivas (repositório fictício)", () => {
  const py = python();
  const inv = construirInventario(Object.keys(py.sintetico_arquivos), py.sintetico_arquivos);
  const r = resumoInventario(inv);
  assert.deepStrictEqual(r, py.sintetico, "Python e TypeScript precisam montar o mesmo grafo");
  // Gabarito escrito à mão (não depende de nenhuma das duas implementações)
  assert.deepEqual(r.privilegiados, ["src/lib/supabase/admin.ts"]);
  const herdaPrivilegio = Object.entries(r.herdadas).filter(([, h]) => h.privilegio).map(([p]) => p).sort();
  assert.deepEqual(herdaPrivilegio, ["src/app/(app)/p/page.tsx", "src/app/api/x/route.ts", "src/lib/a/index.ts", "src/lib/b.ts", "src/lib/c.ts", "src/lib/d.ts", "src/lib/g.ts"]);
  assert.equal(r.herdadas["src/lib/g.ts"]?.privilegio?.[1], "src/lib/supabase/admin.ts", "a origem do privilégio é rastreada pela cadeia");
  assert.deepEqual(r.nao_resolvidos, { "src/lib/f.ts": ["@/lib/nao-existe"] });
  assert.deepEqual(r.calculados, ["src/lib/e.ts"]);
  assert.deepEqual(r.influencia["src/lib/g.ts"], ["api", "pagina"]);
  assert.ok(r.compartilhados.includes("src/lib/g.ts") && r.compartilhados.includes("src/lib/supabase/admin.ts"));
  // puro.ts cabe na gramática do nível 1; usa-puro.ts importa outro arquivo (import não faz parte da gramática)
  assert.deepEqual(r.elegiveis_nivel1, ["src/lib/puro.ts"]);
  assert.ok(inelegibilidade(inv, "src/lib/b.ts").some((m) => m.includes("herda 'privilegio'")));
});

test("paridade: os cenários (patches reais) recebem a mesma classificação, com os mesmos achados na mesma ordem", () => {
  const py = python();
  const inv = inventarioDoRepositorio();
  assert.ok(py.cenarios.length >= 28, `cenários gerados: ${py.cenarios.length}`);
  for (const c of py.cenarios) assert.deepStrictEqual(classificarPatch(inv, c.arquivos), c.python, `cenário divergente: ${c.nome}`);
});

test("gabaritos escritos à mão: rede, navegador e autenticação — TypeScript acerta o nível e repete o Python", () => {
  const py = python();
  const base = join(process.cwd(), "tests", "seguranca");
  const rede = JSON.parse(readFileSync(join(base, "casos-rede.json"), "utf8")) as { conhecidos: string[]; casos: { nome: string; texto: string; nivel: number }[] };
  const nav = JSON.parse(readFileSync(join(base, "casos-navegador.json"), "utf8")) as typeof rede;
  const aut = JSON.parse(readFileSync(join(base, "casos-autenticacao.json"), "utf8")) as { casos: { nome: string; path: string; antes: string; depois: string; nivel: number }[] };
  const tsRede = rede.casos.map((c) => analisarRede(c.texto, new Set(rede.conhecidos)));
  const tsNav = nav.casos.map((c) => analisarNavegador(c.texto, new Set(nav.conhecidos)));
  const tsAut = aut.casos.map((c) => {
    const a = c.antes.split("\n"), d = c.depois.split("\n");
    return analisarAutenticacao(c.path, c.antes, c.depois, d.filter((l) => !a.includes(l)), a.filter((l) => !d.includes(l)));
  });
  rede.casos.forEach((c, i) => assert.equal(maxNivel(tsRede[i] ?? []), c.nivel, `rede: ${c.nome}`));
  nav.casos.forEach((c, i) => assert.equal(maxNivel(tsNav[i] ?? []), c.nivel, `navegador: ${c.nome}`));
  aut.casos.forEach((c, i) => assert.equal(maxNivel(tsAut[i] ?? []), c.nivel, `autenticação: ${c.nome}`));
  assert.deepStrictEqual(tsRede, py.gabaritos.rede, "rede: mesmos achados, mesma ordem");
  assert.deepStrictEqual(tsNav, py.gabaritos.navegador, "navegador: mesmos achados, mesma ordem");
  assert.deepStrictEqual(tsAut, py.gabaritos.autenticacao, "autenticação: mesmos achados, mesma ordem");
});

test("nível 1: só a lista explícita, e cada arquivo dela cumpre os critérios hoje", () => {
  const inv = inventarioDoRepositorio();
  const rastreados = arquivosRastreados();
  const zona1 = rastreados.filter((p) => zonaDoCaminho(p).nivel === 1 && !zonaDoCaminho(p).acao);
  const lista = zonaDoCaminho("src/lib/geo.ts").padroes ?? [];
  assert.deepEqual(zona1, [...lista].sort(), "nenhum arquivo fora da lista explícita pode cair numa zona de nível 1");
  assert.ok(lista.length <= 10, "a lista do nível 1 precisa ser pequena");
  for (const p of lista) {
    assert.ok(!/[*?]/.test(p), `${p}: a lista do nível 1 usa caminhos exatos, não padrões`);
    // A12-02: conteúdo alterado desde a revisão do dono só rebaixa ao nível 3 (não é falha da main)
    assert.deepEqual(inelegibilidade(inv, p).filter((m) => m !== "conteúdo na main diferente do revisado (hash)"), [], `${p} deixou de cumprir os critérios do nível 1 — revisar a lista`);
  }
  // Arquivos novos, testes, rotas, páginas e layouts nunca caem no nível 1
  for (const p of ["src/lib/novo.ts", "tests/correcoes/novo.test.ts", "src/app/(app)/x/page.tsx", "src/app/(app)/layout.tsx", "src/app/api/x/route.ts", "src/components/ui/x.tsx"]) {
    assert.ok((zonaDoCaminho(p).nivel ?? 3) >= 2, `${p} não pode ser nível 1`);
  }
});

test("nível 1: gramática sintática restritiva — gabarito escrito à mão e paridade com o Python", () => {
  const py = python() as SaidaPython & { gabaritos: { gramatica: [string | null, Record<string, string>][]; gramatica_a21: [string | null, Record<string, string>][]; gramatica_a21_omitido: [string | null, Record<string, string>][] } };
  // A21-05 (22ª etapa): quantidade e sha256 dos BYTES exatos dos corpus fixados aqui (e em politica_test.py). Para
  // aprovar casos novos: mudar o arquivo, revisar e atualizar as duas constantes nos dois testes no mesmo commit.
  const CORPUS = [["casos-gramatica.json", 298, "a01ef000a494e22122a54502fea0d1e5dba3d041a2edfc6aca5cf42da19dad7c"],
    ["casos-gramatica-a21.json", 254, "343993b7cfc95fe7dcc0f3bb9cace1e4545ffc56d9e673e1ec6fdd5d57144795"]] as const;   // 22ª etapa: 37, daf8d480…438a; 23ª: 59, c6b4f474…a47e; 24ª: 90, 751b4a49…0877; 25ª: 134, 74537b74…f575; 26ª: 184, 7d065e64…d064
  for (const [arq, qtd, sha] of CORPUS) {
    const bytes = readFileSync(join(process.cwd(), "tests", "seguranca", arq));
    assert.equal(createHash("sha256").update(bytes).digest("hex"), sha, `${arq}: sha256 dos bytes diferente do fixado (A21-05)`);
    assert.equal((JSON.parse(bytes.toString("utf8")) as { casos: unknown[] }).casos.length, qtd, `${arq}: quantidade de casos diferente de ${qtd} (A21-05)`);
  }
  const g21 = JSON.parse(readFileSync(join(process.cwd(), "tests", "seguranca", "casos-gramatica-a21.json"), "utf8")) as { casos: { nome: string; texto: string; aceita: boolean; exigidos: unknown }[] };
  const ts21 = g21.casos.map((c) => verificarGramatica(c.texto, c.exigidos as string[] | null));
  g21.casos.forEach((c, i) => assert.equal(ts21[i]?.[0] === null, c.aceita, `gramática A21: ${c.nome} (${ts21[i]?.[0]})`));
  assert.deepStrictEqual(ts21, py.gabaritos.gramatica_a21, "gramática A21: mesmas mensagens e mesmos exports nos dois lados");
  const omitir = verificarGramatica as unknown as (texto: string) => [string | null, Record<string, string>];   // A21-03: argumento omitido de fato
  assert.deepStrictEqual(g21.casos.map((c) => omitir(c.texto)), py.gabaritos.gramatica_a21_omitido, "gramática A21-03: argumento omitido igual nos dois lados");
  assert.deepStrictEqual(g21.casos.map((c) => omitir(c.texto)), g21.casos.map((c) => verificarGramatica(c.texto, [])), "gramática A21-03: omitido = lista vazia");
  const g = JSON.parse(readFileSync(join(process.cwd(), "tests", "seguranca", "casos-gramatica.json"), "utf8")) as { casos: { nome: string; texto: string; aceita: boolean; exigidos?: unknown }[] };
  const ts = g.casos.map((c) => verificarGramatica(c.texto, "exigidos" in c ? (c.exigidos as string[] | null) : [c.texto]));   // A20-04: sem "exigidos", o caso declara o arquivo inteiro como trecho revisado (garantias sempre aplicadas)
  g.casos.forEach((c, i) => assert.equal(ts[i]?.[0] === null, c.aceita, `gramática: ${c.nome} (${ts[i]?.[0]})`));
  assert.deepStrictEqual(ts, py.gabaritos.gramatica, "gramática: mesmas mensagens e mesmos exports nos dois lados");
  // A17-02: módulo acima do limite é recusado pelo tamanho, antes de qualquer análise (tempo de recusa constante)
  for (const tam of [300_000, 2_000_000]) {
    const grande = `const z = "${"a".repeat(tam)}";\n`;
    const t0 = performance.now();
    const [m] = verificarGramatica(grande, null);
    const ms = performance.now() - t0;
    assert.match(m ?? "", /arquivo com mais de 8192 bytes/, `módulo de ${tam} caracteres recusado pelo tamanho`);
    assert.ok(ms < 200, `recusa de módulo de ${tam} caracteres levou ${Math.round(ms)}ms`);
  }
  for (const e of POLITICA.nivel1.lista) {
    const [motivo, exp] = verificarGramatica(readFileSync(e.caminho, "utf8"), e.retornos_exigidos ?? []);   // A16-07: texto bruto
    assert.equal(motivo, null, `${e.caminho} precisa caber na gramática`);
    assert.deepEqual(exp, e.exportados, `${e.caminho}: exports e assinatura revisados`);
  }
});
