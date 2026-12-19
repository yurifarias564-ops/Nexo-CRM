// Testes unitários da lógica de servidor (parsers de webhook, telefone, dinheiro, CPF/CNPJ).
// Rodar: npm run test:unit
import { test } from "node:test";
import assert from "node:assert/strict";
import { parseWebhook as parseMeta } from "@/lib/whatsapp/meta";
import { parseWebhook as parseEvo, normalizeRecord, waIdFromKey } from "@/lib/whatsapp/evolution";
import { between, formatPhone, normalizePhone, norm } from "@/lib/utils";
import { isValidCpfCnpj } from "@/lib/asaas";
import { parseMoney } from "@/lib/spreadsheet";
import { bestMatch } from "@/lib/voice";
import { e164, parseHangup, trustedRecordingUrl } from "@/lib/voip/api4com";
import { ResolvedAction, describe as describeAction } from "@/lib/voice-actions";
import { SupabaseConfigError, foraDeProduction, supabaseAnonKey, supabaseUrl } from "@/lib/supabase/config";
import { AppUrlConfigError, resolveAppUrl } from "@/lib/app-url";
import { appUrl } from "@/lib/env";
import { inboundUrl, olxRedirect } from "@/lib/portals";
import { igRedirectUri } from "@/lib/instagram";
import { webhookUrl as asaasLojaWebhookUrl } from "@/lib/payments/asaas-store";
import { shareUrl } from "@/lib/team-server/share";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

test("telefone: normaliza formatos brasileiros", () => {
  assert.equal(normalizePhone("(85) 99999-8888"), "5585999998888");
  assert.equal(normalizePhone("+55 85 99999-8888"), "5585999998888");
  assert.equal(normalizePhone("85 3333-4444"), "558533334444");
  assert.equal(normalizePhone("0055 11 91234-5678"), "5511912345678");
  assert.equal(normalizePhone("abc"), null);
  assert.equal(normalizePhone("123"), null);
  assert.equal(formatPhone("5585999998888"), "+55 (85) 99999-8888");
});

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

test("dinheiro: aceita formatos BR e internacional", () => {
  assert.equal(parseMoney("R$ 1.234,56"), 1234.56);
  assert.equal(parseMoney("1234.56"), 1234.56);
  assert.equal(parseMoney("1,234.56"), 1234.56);
  assert.equal(parseMoney("2500"), 2500);
  assert.equal(parseMoney(""), null);
  assert.equal(parseMoney("-50"), null);
});

test("CPF/CNPJ: valida dígitos verificadores", () => {
  assert.equal(isValidCpfCnpj("529.982.247-25"), true);
  assert.equal(isValidCpfCnpj("111.111.111-11"), false);
  assert.equal(isValidCpfCnpj("529.982.247-24"), false);
  assert.equal(isValidCpfCnpj("11.222.333/0001-81"), true);
  assert.equal(isValidCpfCnpj("11.222.333/0001-80"), false);
});

test("kanban: posição intermediária", () => {
  assert.equal(between(undefined, undefined), 0);
  assert.equal(between(10, 20), 15);
  assert.equal(between(undefined, 0), -1024);
  assert.equal(between(5, undefined), 1029);
});

test("voz: casa nomes ignorando acento e caixa", () => {
  const stages = [{ name: "Novo lead" }, { name: "Negociação" }, { name: "Proposta enviada" }];
  assert.equal(bestMatch(stages, "negociacao")?.name, "Negociação");
  assert.equal(bestMatch(stages, "coluna de negociação")?.name, "Negociação");
  assert.equal(bestMatch(stages, "proposta")?.name, "Proposta enviada");
  assert.equal(bestMatch(stages, "financeiro"), null);
  assert.equal(norm("  Anúncio!! "), "anuncio");
});

test("voz: valida e descreve ações", () => {
  const a = ResolvedAction.parse({
    kind: "move_lead", leadId: "00000000-0000-4000-8000-000000000001", leadName: "Yuri", leadCandidates: [],
    stageId: "00000000-0000-4000-8000-000000000002", stageName: "Negociação",
  });
  assert.equal(describeAction(a), 'Mover Yuri para "Negociação"');
  assert.throws(() => ResolvedAction.parse({ kind: "delete_everything" }));
});

test("Meta: mensagem recebida, status e nome do contato", () => {
  const batches = parseMeta({
    entry: [{ changes: [{ field: "messages", value: {
      metadata: { phone_number_id: "123" },
      contacts: [{ wa_id: "5585999998888", profile: { name: "Yuri" } }],
      messages: [
        { id: "wamid.1", from: "5585999998888", timestamp: "1700000000", type: "text", text: { body: "Oi!" } },
        { id: "wamid.2", from: "5585999998888", timestamp: "1700000001", type: "image", image: { id: "MEDIA1", mime_type: "image/jpeg", caption: "foto" } },
        { id: "wamid.3", from: "5585999998888", timestamp: "1700000002", type: "reaction", reaction: {} },
      ],
      statuses: [{ id: "wamid.0", status: "read" }],
    } }] }],
  });
  assert.equal(batches.length, 1);
  const b = batches[0]!;
  assert.equal(b.phoneNumberId, "123");
  assert.equal(b.historical, false);
  assert.equal(b.messages.length, 2, "reação deve ser ignorada");
  assert.equal(b.messages[0]!.contact_name, "Yuri");
  assert.equal(b.messages[0]!.body, "Oi!");
  assert.equal(b.messages[0]!.sent_at, new Date(1700000000 * 1000).toISOString());
  assert.equal(b.messages[1]!.type, "image");
  assert.equal(b.messages[1]!.media_ref, "MEDIA1");
  assert.deepEqual(b.statuses, [{ external_id: "wamid.0", status: "read" }]);
});

test("Meta: histórico de coexistência e ecos do celular", () => {
  const [h] = parseMeta({ entry: [{ changes: [{ field: "history", value: {
    metadata: { phone_number_id: "123" },
    history: [{ threads: [{ id: "5511912345678", messages: [
      { id: "h1", from: "5511912345678", timestamp: "1690000000", type: "text", text: { body: "cliente" } },
      { id: "h2", from: "558533334444", timestamp: "1690000100", type: "text", text: { body: "empresa" } },
    ] }] }],
  } }] }] });
  assert.equal(h!.historical, true);
  assert.equal(h!.messages[0]!.direction, "in");
  assert.equal(h!.messages[1]!.direction, "out");
  assert.equal(h!.messages[1]!.wa_id, "5511912345678");

  const [e] = parseMeta({ entry: [{ changes: [{ field: "smb_message_echoes", value: {
    metadata: { phone_number_id: "123" },
    message_echoes: [{ id: "e1", from: "558533334444", to: "5511912345678", timestamp: "1700000000", type: "text", text: { body: "enviado pelo celular" } }],
  } }] }] });
  assert.equal(e!.messages[0]!.direction, "out");
  assert.equal(e!.messages[0]!.wa_id, "5511912345678");
});

test("Meta: payload malformado não quebra", () => {
  assert.deepEqual(parseMeta(null), []);
  assert.deepEqual(parseMeta({ entry: [{ changes: [{ field: "messages", value: {} }] }] }), []);
});

test("Evolution: mensagens, grupos ignorados, LID e eco", () => {
  const evt = parseEvo({ event: "messages.upsert", data: {
    key: { remoteJid: "5585999998888@s.whatsapp.net", fromMe: false, id: "ABC" },
    pushName: "Yuri", message: { conversation: "Olá" }, messageTimestamp: 1700000000,
  } });
  assert.equal(evt.messages.length, 1);
  assert.equal(evt.messages[0]!.wa_id, "5585999998888");
  assert.equal(evt.messages[0]!.direction, "in");
  assert.equal(evt.messages[0]!.contact_name, "Yuri");

  const grp = parseEvo({ event: "MESSAGES_UPSERT", data: { key: { remoteJid: "123@g.us", id: "G" }, message: { conversation: "grupo" } } });
  assert.equal(grp.messages.length, 0, "grupos são ignorados");

  assert.equal(waIdFromKey({ remoteJid: "999@lid", remoteJidAlt: "5585999998888@s.whatsapp.net" }), "5585999998888");
  assert.equal(waIdFromKey({ remoteJid: "999@lid" }), "999@lid");

  const out = normalizeRecord({ key: { remoteJid: "5585999998888@s.whatsapp.net", fromMe: true, id: "OUT1" }, message: { extendedTextMessage: { text: "resposta" } }, messageTimestamp: "1700000000" });
  assert.equal(out?.direction, "out");
  assert.equal(out?.body, "resposta");

  const img = normalizeRecord({ key: { remoteJid: "5585999998888@s.whatsapp.net", id: "IMG" }, message: { ephemeralMessage: { message: { imageMessage: { caption: "foto", mimetype: "image/jpeg" } } } } });
  assert.equal(img?.type, "image");
  assert.equal(img?.media_ref, "IMG", "mídia é baixada sob demanda pelo id");
});

test("Evolution: histórico, status e conexão", () => {
  const set = parseEvo({ event: "messages.set", data: { messages: [
    { key: { remoteJid: "5511912345678@s.whatsapp.net", id: "H1", fromMe: false }, message: { conversation: "antiga" }, messageTimestamp: 1600000000 },
    { key: { remoteJid: "status@broadcast", id: "S" }, message: { conversation: "status" } },
  ] } });
  assert.equal(set.historical, true);
  assert.equal(set.messages.length, 1);

  const upd = parseEvo({ event: "messages.update", data: [{ keyId: "OUT1", status: "READ" }, { keyId: "X", status: "WHATEVER" }] });
  assert.deepEqual(upd.statuses, [{ external_id: "OUT1", status: "read" }]);

  assert.equal(parseEvo({ event: "connection.update", data: { state: "open" } }).connection, "open");
  assert.equal(parseEvo({ event: "qrcode.updated", data: { qrcode: { base64: "data:image/png;base64,AAA" } } }).qr, "data:image/png;base64,AAA");
  assert.deepEqual(parseEvo({}).messages, []);
});

test("Meta: lista só modelos aprovados e enviáveis com texto", async () => {
  const { listTemplates, renderTemplate } = await import("@/lib/whatsapp/meta");
  const original = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ data: [
    { name: "boas_vindas", language: "pt_BR", status: "APPROVED", category: "MARKETING", components: [{ type: "BODY", text: "Olá {{1}}, sua proposta de {{2}} está pronta." }] },
    { name: "pendente", language: "pt_BR", status: "PENDING", category: "UTILITY", components: [{ type: "BODY", text: "x" }] },
    { name: "com_imagem", language: "pt_BR", status: "APPROVED", category: "MARKETING", components: [{ type: "HEADER", format: "IMAGE" }, { type: "BODY", text: "y" }] },
    { name: "botao_url", language: "pt_BR", status: "APPROVED", category: "UTILITY", components: [{ type: "BODY", text: "z" }, { type: "BUTTONS", buttons: [{ type: "URL", url: "https://x.com/{{1}}" }] }] },
    { name: "simples", language: "en_US", status: "APPROVED", category: "UTILITY", components: [{ type: "HEADER", format: "TEXT", text: "Oi" }, { type: "BODY", text: "Sem variáveis" }] },
  ] }), { status: 200, headers: { "Content-Type": "application/json" } })) as typeof fetch;
  try {
    const list = await listTemplates("123", "tok");
    assert.deepEqual(list.map((t) => `${t.name}:${t.params}`), ["boas_vindas:2", "simples:0"]);
    assert.equal(renderTemplate(list[0]!.body, ["Yuri", "R$ 1.500"]), "Olá Yuri, sua proposta de R$ 1.500 está pronta.");
  } finally {
    globalThis.fetch = original;
  }
});

test("mídia: tipo enviado ao WhatsApp a partir do arquivo", async () => {
  const { mediaKind } = await import("@/lib/send");
  assert.equal(mediaKind("image/jpeg"), "image");
  assert.equal(mediaKind("image/webp"), "document", "webp não é aceito como imagem pela Meta");
  assert.equal(mediaKind("video/mp4"), "video");
  assert.equal(mediaKind("audio/ogg"), "audio");
  assert.equal(mediaKind("application/pdf"), "document");
});

test("voz: novas ações (editar lead e enviar mensagem)", () => {
  const id = "00000000-0000-4000-8000-000000000001";
  const up = ResolvedAction.parse({ kind: "update_lead", leadId: id, leadName: "Yuri", leadCandidates: [], patch: { phone: "5585999998888" } });
  assert.equal(describeAction(up), "Atualizar Yuri: telefone → +5585999998888");
  const msg = ResolvedAction.parse({ kind: "send_message", leadId: id, leadName: "Yuri", leadCandidates: [], text: "Proposta enviada!" });
  assert.equal(describeAction(msg), 'Enviar WhatsApp para Yuri: "Proposta enviada!"');
  assert.throws(() => ResolvedAction.parse({ kind: "update_lead", leadId: id, leadName: "Y", leadCandidates: [], patch: {} }));
  assert.throws(() => ResolvedAction.parse({ kind: "update_lead", leadId: id, leadName: "Y", leadCandidates: [], patch: { phone: "abc" } }));
});

test("agenda: horário falado vira o instante certo no fuso do usuário", async () => {
  const { zonedToUtc, nowInZone, formatWhen, isValidTimeZone } = await import("@/lib/time");
  assert.equal(zonedToUtc("2026-10-23T10:00", "America/Fortaleza")?.toISOString(), "2026-10-23T13:00:00.000Z");
  assert.equal(zonedToUtc("2026-10-23T10:00", "America/Sao_Paulo")?.toISOString(), "2026-10-23T13:00:00.000Z");
  assert.equal(zonedToUtc("2026-07-01T10:00", "America/New_York")?.toISOString(), "2026-07-01T14:00:00.000Z", "horário de verão");
  assert.equal(zonedToUtc("2026-12-01T10:00", "America/New_York")?.toISOString(), "2026-12-01T15:00:00.000Z", "horário padrão");
  assert.equal(zonedToUtc("amanhã 10h", "America/Fortaleza"), null);
  assert.equal(nowInZone("America/Fortaleza", new Date("2026-10-22T14:02:00Z")), "2026-10-22T11:02 (quinta-feira)");
  assert.equal(formatWhen("2026-10-23T13:00:00.000Z", "America/Fortaleza"), "sex., 23/10 às 10:00");
  assert.equal(isValidTimeZone("America/Fortaleza"), true);
  assert.equal(isValidTimeZone("Marte/Base"), false);
});

test("voz: agendamento descreve horário, etapa e Google Agenda", () => {
  const a = ResolvedAction.parse({
    kind: "schedule_meeting", leadId: "00000000-0000-4000-8000-000000000001", leadName: "Yuri", leadCandidates: [],
    start: "2026-10-23T13:00:00.000Z", end: "2026-10-23T14:00:00.000Z", timeZone: "America/Fortaleza",
    title: "Reunião com Yuri", moveToStage: "Agendamento", google: true,
  });
  assert.equal(describeAction(a), 'Agendar "Reunião com Yuri" — sex., 23/10 às 10:00 (60 min) e mover Yuri para "Agendamento" · Google Agenda');
  assert.throws(() => ResolvedAction.parse({ ...a, start: "amanhã" }));
});

test("mensagem agendada: voz descreve envio e falhas são classificadas", async () => {
  const a = ResolvedAction.parse({
    kind: "schedule_message", leadId: "00000000-0000-4000-8000-000000000001", leadName: "Yuri", leadCandidates: [],
    sendAt: "2026-10-31T12:00:00.000Z", timeZone: "America/Fortaleza",
    text: "E aí, meu patrão, tudo certo? Vamos dar continuidade no nosso atendimento.", provider: "evolution",
  });
  assert.equal(describeAction(a), 'Enviar WhatsApp para Yuri em sáb., 31/10 às 09:00: "E aí, meu patrão, tudo certo? Vamos dar continuidade no nosso atendimento."');

  const { isPermanent, friendly } = await import("@/lib/scheduled");
  const { HttpError } = await import("@/lib/http");
  const { WindowClosedError } = await import("@/lib/send");
  assert.equal(isPermanent(new WindowClosedError()), true, "janela de 24h: não adianta tentar de novo");
  assert.match(friendly(new WindowClosedError()), /modelo/);
  assert.equal(isPermanent(new HttpError(422, "sem telefone")), true);
  assert.equal(isPermanent(new HttpError(502, "WhatsApp fora do ar")), false, "erro do provedor: tenta de novo");
  assert.equal(isPermanent(new HttpError(429, "limite")), false);
  assert.equal(isPermanent(new Error("timeout")), false);
});

// ---------------------------------------------------------------------------
// Relatórios
// ---------------------------------------------------------------------------
import { evaluateGoals, type Metrics, type ReportData } from "@/lib/reports/data";
import { currentPeriod, isLastDayOfMonth, monthRange, periodLabel, previousPeriod, shiftPeriod } from "@/lib/reports/period";
import { renderReportPdf, sanitize } from "@/lib/reports/pdf";
import { factSheet, WrittenReport } from "@/lib/reports/writer";
import { Blueprint, templateKind } from "@/lib/reports/blueprint";
import { PDFDocument } from "pdf-lib";

const metrics = (p: Partial<Metrics> = {}): Metrics => ({
  new_leads: 120, won_count: 18, won_value: 54000, lost_count: 12, calls: 210, calls_answered: 140, scheduled_sent: 60,
  appointments: 35, appointments_held: 28, messages_in: 900, messages_out: 1100, open_count: 40, open_value: 98000,
  by_source: [{ name: "Instagram", count: 70 }, { name: "Indicação", count: 50 }],
  won_by_source: [{ name: "Indicação", count: 11, value: 36000 }], by_stage: [{ name: "Novo", count: 20 }],
  won_by_owner: [{ name: "Ana", count: 10, value: 30000 }], followups: 270, conversion: 60, ...p,
});

test("relatório: metas avaliadas sem IA (bateu / não bateu)", () => {
  const g = evaluateGoals([
    { metric: "won_count", target: 15 }, { metric: "won_value", target: 60000 }, { metric: "calls", target: 210 },
    { metric: "followups", target: 0 }, { metric: "inexistente", target: 5 },
  ], metrics());
  assert.equal(g.length, 3, "ignora meta zerada e métrica desconhecida");
  assert.deepEqual(g.map((x) => [x.metric, x.hit]), [["won_count", true], ["won_value", false], ["calls", true]]);
  assert.equal(g[1]!.pct, 90);
  assert.equal(g[1]!.money, true);
});

// ---------------------------------------------------------------------------------------------
// Histórico de migrations (regras em tests/lib/historico.mjs; ver supabase/MIGRATIONS.md).
// Cada arquivo é APLICADO (ligado a versões reais da produção, não pode ser editado) ou PENDENTE
// (declarado em fora_da_producao, com justificativa; nunca contado como aplicado).
// ---------------------------------------------------------------------------------------------
type Historico = { erros: string[]; aplicadas: string[]; pendentes: string[] };
type Verificador = (e: { arquivos: Record<string, string>; manifesto: unknown }) => Historico;
const carregarHistorico = async () => {
  const { readFileSync, readdirSync } = await import("node:fs");
  const lib = (await import(`${process.cwd()}/tests/lib/historico.mjs`)) as { verificarHistorico: Verificador; normalizarSql: (s: string) => string; md5: (s: string) => string };
  const dir = `${process.cwd()}/supabase/migrations`;
  const arquivos = Object.fromEntries(readdirSync(dir).filter((f) => f.endsWith(".sql")).map((f) => [f, readFileSync(`${dir}/${f}`, "utf8")]));
  const manifesto = JSON.parse(readFileSync(`${process.cwd()}/supabase/historico-producao.json`, "utf8"));
  return { ...lib, arquivos, manifesto };
};

test("migrations: repositório confere com o histórico registrado da produção", async () => {
  const { verificarHistorico, arquivos, manifesto } = await carregarHistorico();
  const r = verificarHistorico({ arquivos, manifesto });
  assert.deepEqual(r.erros, []);
  assert.deepEqual(r.pendentes, ["20261022050100_drop_duplicate_index.sql"], "pendentes hoje: só a drop_duplicate_index");
  assert.ok(!r.aplicadas.includes("20261022050100_drop_duplicate_index.sql"), "pendente nunca conta como aplicada");
});

test("migrations: pendente só é aceita quando declarada e válida", async () => {
  const { verificarHistorico, normalizarSql, md5 } = await carregarHistorico();
  // Histórico fictício: duas migrations aplicadas na "produção"
  const A = "20990101000000_a.sql", B = "20990102000000_b.sql", NOVA = "20990301000000_nova.sql";
  const base = { [A]: "create table t (id int);", [B]: "alter table t add column x int;" };
  const manifesto = (extra: Record<string, unknown> = {}) => ({
    total_producao: 2,
    correspondencias: [
      { producao: [{ versao: "20990101000001", nome: "a", hash: md5(normalizarSql(base[A])) }], arquivos: [A], relacao: "identica" },
      { producao: [{ versao: "20990102000001", nome: "b", hash: md5(normalizarSql(base[B])) }], arquivos: [B], relacao: "identica" },
    ],
    hash_dos_arquivos: { [A]: md5(normalizarSql(base[A])), [B]: md5(normalizarSql(base[B])) },
    fora_da_producao: [],
    arquivos_ainda_fora_da_main: {},
    ...extra,
  });
  const pend = (o: Record<string, unknown> = {}) => ({ arquivo: NOVA, situacao: "pendente_de_aplicacao", nota: "Cria índice novo; aguarda aprovação para produção.", ...o });
  const comNova = { ...base, [NOVA]: "create index t_x on t (x);" };
  const tem = (r: Historico, trecho: string) => r.erros.some((e) => e.includes(trecho));

  // Sem nada novo: tudo certo
  assert.deepEqual(verificarHistorico({ arquivos: base, manifesto: manifesto() }).erros, []);
  // Arquivo novo SEM declarar: recusado
  assert.ok(tem(verificarHistorico({ arquivos: comNova, manifesto: manifesto() }), "migration sem registro"));
  // Arquivo novo declarado como pendente: aceito, e não conta como aplicado
  const ok = verificarHistorico({ arquivos: comNova, manifesto: manifesto({ fora_da_producao: [pend()] }) });
  assert.deepEqual(ok.erros, []);
  assert.deepEqual(ok.pendentes, [NOVA]);
  assert.deepEqual(ok.aplicadas, [A, B]);
  // Pendente pode mudar até ser aplicada
  assert.deepEqual(verificarHistorico({ arquivos: { ...comNova, [NOVA]: "create index t_x2 on t (x);" }, manifesto: manifesto({ fora_da_producao: [pend()] }) }).erros, []);
  // Situação inválida ou sem justificativa: recusada
  assert.ok(tem(verificarHistorico({ arquivos: comNova, manifesto: manifesto({ fora_da_producao: [pend({ situacao: "aplicada" })] }) }), "situação inválida"));
  assert.ok(tem(verificarHistorico({ arquivos: comNova, manifesto: manifesto({ fora_da_producao: [pend({ nota: "" })] }) }), "sem justificativa"));
  // Pendente apontando para arquivo inexistente: recusada
  assert.ok(tem(verificarHistorico({ arquivos: base, manifesto: manifesto({ fora_da_producao: [pend()] }) }), "não existe"));
  // Declarada duas vezes: recusada
  assert.ok(tem(verificarHistorico({ arquivos: comNova, manifesto: manifesto({ fora_da_producao: [pend(), pend()] }) }), "duas vezes"));
  // Pendente E aplicada ao mesmo tempo: recusada
  assert.ok(tem(verificarHistorico({ arquivos: base, manifesto: manifesto({ fora_da_producao: [pend({ arquivo: A })] }) }), "pendente E como aplicado"));
  // Pendente com versão que já existe na produção: recusada (não pode se passar por aplicada)
  const disfarcada = "20990102000001_nova.sql";
  assert.ok(tem(verificarHistorico({ arquivos: { ...base, [disfarcada]: "select 1;" }, manifesto: manifesto({ fora_da_producao: [pend({ arquivo: disfarcada })] }) }), "versão que já existe na produção"));
  // "Promover" uma pendente a aplicada sem versão real da produção: recusado
  const m = manifesto();
  m.correspondencias.push({ producao: [], arquivos: [NOVA], relacao: "identica" });
  assert.ok(tem(verificarHistorico({ arquivos: comNova, manifesto: m }), "sem arquivo ou sem versão"));
  // Inventar uma versão de produção para ela: recusado (total da produção não bate)
  const m2 = manifesto({ hash_dos_arquivos: { ...manifesto().hash_dos_arquivos, [NOVA]: md5(normalizarSql(comNova[NOVA])) } });
  m2.correspondencias.push({ producao: [{ versao: "20990301000001", nome: "nova", hash: md5(normalizarSql(comNova[NOVA])) }], arquivos: [NOVA], relacao: "identica" });
  assert.ok(tem(verificarHistorico({ arquivos: comNova, manifesto: m2 }), "difere de total_producao"));
  // Editar migration já aplicada: recusado
  assert.ok(tem(verificarHistorico({ arquivos: { ...base, [B]: "alter table t add column y int;" }, manifesto: manifesto() }), "já aplicada foi editada"));
});

test("relatório: períodos e último dia do mês no fuso da empresa", () => {
  assert.equal(previousPeriod("2026-01"), "2025-12");
  assert.equal(shiftPeriod("2026-12", 1), "2027-01");
  assert.equal(shiftPeriod("2026-03", -14), "2025-01");
  assert.equal(periodLabel("2026-10"), "Outubro de 2026");
  const r = monthRange("2026-10", "America/Sao_Paulo");
  assert.equal(r.from.toISOString(), "2026-10-01T03:00:00.000Z");
  assert.equal(r.to.toISOString(), "2026-11-01T03:00:00.000Z");
  // 31/10 às 22h em São Paulo = 01/11 01h UTC: ainda é o último dia lá
  const at = new Date("2026-11-01T01:00:00Z");
  assert.equal(isLastDayOfMonth("America/Sao_Paulo", at), true);
  assert.equal(currentPeriod("America/Sao_Paulo", at), "2026-10");
  assert.equal(isLastDayOfMonth("UTC", at), false);
  assert.equal(isLastDayOfMonth("America/Sao_Paulo", new Date("2026-10-30T15:00:00Z")), false);
  assert.equal(isLastDayOfMonth("America/Sao_Paulo", new Date("2027-02-28T15:00:00Z")), true, "fevereiro");
  assert.equal(isLastDayOfMonth("America/Sao_Paulo", new Date("2028-02-28T15:00:00Z")), false, "bissexto");
});

test("relatório: PDF aceita só caracteres da fonte padrão", () => {
  assert.equal(sanitize("Meta → batida ✓ 🚀 ação"), "Meta -> batida OK  ação");
  assert.equal(sanitize("R$ 1.500,00"), "R$ 1.500,00");
});

test("relatório: tipos de modelo aceitos", () => {
  assert.equal(templateKind("application/pdf", "x.bin"), "pdf");
  assert.equal(templateKind("", "Relatório.DOCX"), "docx");
  assert.equal(templateKind("image/png", "foto.png"), null);
  assert.equal(Blueprint.safeParse({ title: "x", tone: "y", sections: [] }).success, false, "precisa de seção");
});

const sampleData = (): ReportData => ({
  orgName: "Clínica Sorriso", period: "2026-10", periodLabel: "Outubro de 2026", timeZone: "America/Sao_Paulo",
  current: metrics(), previous: metrics({ new_leads: 100, won_count: 12, won_value: 40000 }),
  goals: evaluateGoals([{ metric: "won_count", target: 15 }, { metric: "won_value", target: 60000 }], metrics()),
  notes: "Campanha de Instagram pausada dia 10.",
  team: [
    { seller: "Ana", rows: [{ metric: "Contatos no WhatsApp", unit: "count", actual: 700, target: 660, previous: 500 }, { metric: "Faturamento", unit: "money", actual: 30000, target: 40000, previous: 20000 }] },
    { seller: "Bia", rows: [{ metric: "Contatos no WhatsApp", unit: "count", actual: 400, target: 660, previous: 450 }, { metric: "Faturamento", unit: "money", actual: 24000, target: null, previous: 0 }] },
  ],
});

test("relatório: ficha de dados traz números, variação e metas já calculadas", () => {
  const f = factSheet(sampleData());
  assert.match(f, /Leads recebidos: 120 \| 100 \| \+20%/);
  assert.match(f, /\[won_count\] Vendas \(quantidade\): meta 15, realizado 18 \(120%\) → BATEU/);
  assert.match(f, /\[won_value\].*→ NÃO BATEU/);
  assert.match(f, /Campanha de Instagram pausada/);
  assert.match(f, /Contatos no WhatsApp: 700 \| 660 \| 500 → BATEU \(106%\)/);
  assert.match(f, /Contatos no WhatsApp: 400 \| 660 \| 450 → NÃO BATEU/);
});

test("relatório: gera PDF válido com várias páginas", async () => {
  const written = WrittenReport.parse({
    title: "Relatório Mensal de Resultados", headline: "Mês com recorde de vendas → 18 fechamentos 🎉",
    sections: Array.from({ length: 6 }, (_, i) => ({
      title: `Seção ${i + 1}`, paragraphs: ["Texto longo ".repeat(120)], bullets: ["Ponto A", "Ponto B com acentuação: ação, atenção"],
    })),
    goal_comments: [{ metric: "won_count", comment: "Bateu pela alta de indicações." }, { metric: "won_value", comment: "Ticket médio caiu." }],
    next_steps: ["Retomar campanha", "Dobrar follow-up"], whatsapp_caption: "Segue o relatório",
  });
  const bytes = await renderReportPdf(sampleData(), written);
  assert.equal(Buffer.from(bytes.subarray(0, 5)).toString(), "%PDF-");
  const doc = await PDFDocument.load(bytes);
  assert.ok(doc.getPageCount() >= 3, `páginas: ${doc.getPageCount()}`);
  assert.match(doc.getTitle() ?? "", /Clínica Sorriso/);
  if (process.env.SAVE_SAMPLE_PDF) (await import("node:fs")).writeFileSync(process.env.SAVE_SAMPLE_PDF, bytes);
});

import { addDays, conv, dayGoalItems, dayProgress, delta as tDelta, filledDays, goalFor, monthDays as tMonthDays, parseBRL, periodAt, periodList, periodScore, totals as tTotals, weekdaysBetween, weekStart, type TeamMetric, type TeamSeller } from "@/lib/team";

const tm = (p: Partial<TeamMetric> & { id: string }): TeamMetric => ({ name: p.id, unit: "count", source: "manual", role: "todos", result_of: null, daily_target: null, weekly_target: null, monthly_target: null, active: true, position: 0, ...p });
const sdr: TeamSeller = { id: "s1", name: "Alison", user_id: null, active: true, position: 0, role: "sdr", store_id: "matriz" };
const closer: TeamSeller = { id: "s2", name: "Lucas", user_id: null, active: true, position: 1, role: "closer", store_id: "matriz" };

test("time: meta individual sobrepõe a padrão; semana e mês derivam da diária (5 e 20 dias úteis)", () => {
  const lig = tm({ id: "lig", role: "sdr", daily_target: 20 });
  assert.deepEqual(goalFor([], lig, "s1"), { daily: 20, weekly: 100, monthly: 400 });
  assert.deepEqual(goalFor([{ seller_id: "s1", metric_id: "lig", daily_target: 25, weekly_target: null, monthly_target: 480 }], lig, "s1"), { daily: 25, weekly: 125, monthly: 480 });
});

test("time: metas por função, % do dia e conversão", () => {
  const ms = [tm({ id: "lig", role: "sdr", daily_target: 20 }), tm({ id: "efet", role: "sdr", result_of: "lig" }), tm({ id: "aval", role: "closer", daily_target: 3 }),
    tm({ id: "os", role: "closer", source: "os_count", daily_target: 4 }), tm({ id: "fat", role: "closer", source: "os_value", unit: "money" })];
  assert.deepEqual(dayGoalItems(ms, [], sdr).map((x) => x.m.id), ["lig"], "SDR só vê metas de SDR; resultado não é meta");
  assert.deepEqual(dayGoalItems(ms, [], closer).map((x) => x.m.id), ["aval", "os"], "closer: atividade + OS; faturamento não entra no dia");
  const vals: Record<string, number> = { aval: 3, os: 2 };
  assert.equal(dayProgress(dayGoalItems(ms, [], closer), (id) => vals[id] ?? 0), 75);
  assert.equal(conv(6, 20), 30);
  assert.equal(conv(1, 0), null);
  assert.equal(periodScore(ms, [], closer, (id) => ({ aval: 60, os: 40, fat: 55000 })[id] ?? 0, 110000), 67, "média de 100%, 50% e 50% (faturamento x meta da loja)");
});

test("time: ciclos de 30 dias a partir do início da consultoria", () => {
  const p = periodAt("2026-10-22", "2026-10-14");
  assert.deepEqual([p.label, p.from, p.to], ["Ciclo 1 · 14/10 a 12/11", "2026-10-14", "2026-11-12"]);
  assert.equal(periodAt("2026-11-13", "2026-10-14").short, "Ciclo 2");
  assert.equal(periodAt("2026-10-22", null).label, "Outubro de 2026");
  assert.equal(periodAt("2026-01-10", null, -1).key, "2025-12");
  assert.equal(periodList("2026-12-20", "2026-10-14").length, 3, "lista só até o ciclo 1");
  assert.equal(weekStart("2026-10-22"), "2026-10-19", "semana começa na segunda");
  assert.equal(weekdaysBetween("2026-10-22", "2026-10-31"), 7);
  assert.equal(addDays("2026-12-31", 1), "2027-01-01");
  assert.deepEqual(tMonthDays("2028-02"), { first: "2028-02-01", last: "2028-02-29", days: 29 });
});

test("time: valores, dias preenchidos e dinheiro em formato brasileiro", () => {
  const vals = [
    { seller_id: "s1", metric_id: "m1", day: "2026-10-01", value: 10 }, { seller_id: "s1", metric_id: "m1", day: "2026-10-02", value: 5 },
    { seller_id: "s1", metric_id: "auto", day: "2026-10-03", value: 3 },
  ];
  assert.equal(tTotals(vals).get("s1:m1"), 15);
  assert.equal(tTotals(vals, "2026-10-02", "2026-10-02").get("s1:m1"), 5);
  assert.equal(filledDays(vals, new Set(["m1"])).get("s1"), 2);
  assert.equal(tDelta(150, 100), 50);
  assert.equal(tDelta(5, 0), null);
  assert.equal(parseBRL("R$ 1.850,50"), 1850.5);
  assert.equal(parseBRL("1850.5"), 1850.5);
  assert.equal(parseBRL("110.000"), 110000, "ponto de milhar");
  assert.equal(parseBRL("1.250.000,00"), 1250000);
  assert.equal(parseBRL("abc"), null);
});

import { parseCallWebhook } from "@/lib/whatsapp/meta-calls";
import { brVariants } from "@/lib/calls";

const wrap = (field: string, value: Record<string, unknown>) => ({ object: "whatsapp_business_account", entry: [{ id: "waba", changes: [{ field, value: { messaging_product: "whatsapp", metadata: { phone_number_id: "PN1" }, ...value } }] }] });

test("ligações: webhook da Meta (atendeu, cliente ligando, fim, gravação, permissão)", () => {
  const [a] = parseCallWebhook(wrap("calls", { calls: [{ id: "wacid.1", event: "connect", direction: "BUSINESS_INITIATED", biz_opaque_callback_data: "abc", session: { sdp_type: "answer", sdp: "v=0 answer" } }] }));
  assert.equal(a!.phoneNumberId, "PN1");
  assert.deepEqual([a!.calls[0]!.event, a!.calls[0]!.sdpType, a!.calls[0]!.sdp, a!.calls[0]!.opaque], ["connect", "answer", "v=0 answer", "abc"]);
  const [b] = parseCallWebhook(wrap("calls", { contacts: [{ profile: { name: "Yuri" }, wa_id: "5585999998888" }], calls: [{ id: "wacid.2", from: "5585999998888", event: "connect", direction: "USER_INITIATED", session: { sdp_type: "offer", sdp: "v=0 offer" } }] }));
  assert.equal(b!.contactName, "Yuri");
  assert.deepEqual([b!.calls[0]!.direction, b!.calls[0]!.from, b!.calls[0]!.sdpType], ["USER_INITIATED", "5585999998888", "offer"]);
  const [c] = parseCallWebhook(wrap("calls", { calls: [{ id: "wacid.1", event: "terminate", direction: "BUSINESS_INITIATED", status: "COMPLETED", start_time: "1671644824", end_time: "1671644944", duration: 120 }] }));
  assert.deepEqual([c!.calls[0]!.status, c!.calls[0]!.duration, c!.calls[0]!.startTime], ["COMPLETED", 120, 1671644824]);
  const [d] = parseCallWebhook(wrap("calls", { calls: [{ id: "wacid.1", event: "call_recording_available", call_recording: { type: "audio", audio: { id: "MID", url: "https://x/y", mime_type: "audio/ogg" } } }] }));
  assert.deepEqual(d!.calls[0]!.recording, { id: "MID", url: "https://x/y", mime: "audio/ogg" });
  const [e] = parseCallWebhook(wrap("calls", { statuses: [{ id: "wacid.1", type: "call", status: "RINGING" }, { id: "wamid.x", type: "message", status: "read" }] }));
  assert.deepEqual(e!.statuses, [{ id: "wacid.1", status: "RINGING" }]);
  const [f] = parseCallWebhook(wrap("messages", { messages: [{ from: "5585999998888", type: "interactive", interactive: { type: "call_permission_reply", call_permission_reply: { response: "accept", expiration_timestamp: 1745343479, is_permanent: false, response_source: "user_action" } } }] }));
  assert.deepEqual(f!.permissions[0], { waId: "5585999998888", response: "accept", permanent: false, expiresAt: new Date(1745343479000).toISOString() });
  assert.equal(parseCallWebhook(wrap("messages", { messages: [{ from: "1", type: "text", text: { body: "oi" } }] })).length, 0, "mensagem comum não vira evento de ligação");
});

test("ligações: número com e sem o 9º dígito encontra a mesma conversa", () => {
  assert.deepEqual(brVariants("5585999998888").sort(), ["558599998888", "5585999998888"]);
  assert.deepEqual(brVariants("558599998888").sort(), ["558599998888", "5585999998888"]);
  assert.deepEqual(brVariants("14085551234"), ["14085551234"]);
});

test("whatsapp em 1 clique: troca do código e registro do número chamam a Meta certo", async () => {
  process.env.NEXT_PUBLIC_META_APP_ID = "1145128041279591";
  process.env.META_APP_SECRET = "segredo-teste";
  const es = await import("@/lib/whatsapp/embedded");
  const calls: { url: string; init?: RequestInit }[] = [];
  const orig = globalThis.fetch;
  globalThis.fetch = (async (url: string, init?: RequestInit) => {
    calls.push({ url: String(url), init });
    const body = String(url).includes("oauth/access_token") ? { access_token: "TOKEN_EMPRESA" } : String(url).includes("phone_numbers") ? { data: [{ id: "PN9", display_phone_number: "+55 85 9999-8888", verified_name: "Notebook CE" }] } : { success: true };
    return new Response(JSON.stringify(body), { status: 200 });
  }) as typeof fetch;
  try {
    assert.equal(await es.exchangeCode("CODIGO"), "TOKEN_EMPRESA");
    const u = new URL(calls[0]!.url);
    assert.deepEqual([u.pathname.endsWith("/oauth/access_token"), u.searchParams.get("client_id"), u.searchParams.get("client_secret"), u.searchParams.get("code")], [true, "1145128041279591", "segredo-teste", "CODIGO"]);
    assert.equal((await es.listPhones("WABA1", "T"))[0]!.id, "PN9");
    await es.subscribe("WABA1", "T");
    assert.match(calls[2]!.url, /\/WABA1\/subscribed_apps$/);
    await es.register("PN9", "T", "123456");
    assert.match(calls[3]!.url, /\/PN9\/register$/);
    assert.deepEqual(JSON.parse(String(calls[3]!.init?.body)), { messaging_product: "whatsapp", pin: "123456" });
    assert.equal((calls[3]!.init?.headers as Record<string, string>).Authorization, "Bearer T");
  } finally {
    globalThis.fetch = orig;
  }
});

test("Api4Com: telefone no formato da central", () => {
  assert.equal(e164("(85) 99900-3908"), "+5585999003908");
  assert.equal(e164("5585999003908"), "+5585999003908");
  assert.equal(e164("085 3333-4444"), "+558533334444");
  assert.throws(() => e164("123"));
});

test("Api4Com: fim de ligação (webhook)", () => {
  const ev = parseHangup({ eventType: "channel-hangup", id: "abc-1", direction: "outbound", recordUrl: "https://rec.api4com.com/a.mp3", duration: "42", startedAt: "2026-10-24T12:00:00Z", answeredAt: "2026-10-24T12:00:05Z", endedAt: "2026-10-24T12:00:47Z", hangupCause: "NORMAL_CLEARING", metadata: { gateway: "nexo-x", callRowId: "11111111-1111-1111-1111-111111111111" } });
  assert.equal(ev?.id, "abc-1");
  assert.equal(ev?.duration, 42);
  assert.equal(ev?.metadata.callRowId, "11111111-1111-1111-1111-111111111111");
  assert.equal(parseHangup({ eventType: "channel-answer", id: "x" }), null);
  assert.equal(parseHangup({ eventType: "channel-hangup", id: "x", recordUrl: "http://inseguro/a.mp3" })?.recordUrl, null);
  assert.equal(parseHangup("lixo"), null);
});

test("Api4Com: só baixa gravação de endereço público com HTTPS", () => {
  assert.ok(trustedRecordingUrl("https://records.api4com.com/x.mp3"));
  assert.ok(trustedRecordingUrl("https://bucket.s3.amazonaws.com/x.mp3"));
  assert.ok(!trustedRecordingUrl("https://localhost/x.mp3"));
  assert.ok(!trustedRecordingUrl("https://169.254.169.254/latest"));
  assert.ok(!trustedRecordingUrl("http://records.api4com.com/x.mp3"));
  assert.ok(!trustedRecordingUrl("https://user:pw@records.api4com.com/x"));
});

test("Localização: lê coordenadas de link do Google Maps e de texto", async () => {
  const { parseCoords } = await import("@/lib/geo");
  assert.deepEqual(parseCoords("-3.8765, -38.6254"), { latitude: -3.8765, longitude: -38.6254 });
  assert.deepEqual(parseCoords("https://www.google.com/maps/place/Loja/@-3.8765,-38.6254,17z/data=!3m1!4b1!4m6!3m5!1s0x0:0x0!8m2!3d-3.8770!4d-38.6260"), { latitude: -3.877, longitude: -38.626 });
  assert.deepEqual(parseCoords("https://maps.google.com/?q=-3.87,-38.62"), { latitude: -3.87, longitude: -38.62 });
  assert.equal(parseCoords("https://maps.app.goo.gl/abc123"), null);
  assert.equal(parseCoords("999, 10"), null);
});

test("Evolution: vídeo bolinha (ptv) recebido vira vídeo marcado como bolinha", () => {
  const r = normalizeRecord({ key: { remoteJid: "5585999998888@s.whatsapp.net", id: "PTV1" }, message: { ptvMessage: { mimetype: "video/mp4" } }, messageTimestamp: "1700000000" });
  assert.equal(r?.type, "video");
  assert.equal(r?.media_mime, "video/mp4;ptv");
});

test("Pix: BR Code igual ao exemplo do Banco Central e chaves normalizadas", async () => {
  const { brCode, normalizePixKey, displayPixKey } = await import("@/lib/pix");
  assert.equal(brCode({ key: "123e4567-e12b-12d1-a456-426655440000", name: "Fulano de Tal", city: "BRASILIA" }),
    "00020126580014br.gov.bcb.pix0136123e4567-e12b-12d1-a456-4266554400005204000053039865802BR5913Fulano de Tal6008BRASILIA62070503***63041D3D");
  const withValue = brCode({ key: "55255981000100", name: "Yuri Farias de Araújo", city: "Maracanaú", amount: 150.5, txid: "PED-123" });
  assert.match(withValue, /540615\d\.50|5406150\.50/);
  assert.match(withValue, /5921Yuri Farias de Araujo/);
  assert.match(withValue, /6009MARACANAU|6009Maracanau/);
  assert.match(withValue, /0506PED123/);
  assert.equal(normalizePixKey("cnpj", "55.255.981/0001-00"), "55255981000100");
  assert.equal(displayPixKey("cnpj", "55255981000100"), "55.255.981/0001-00");
  assert.equal(normalizePixKey("phone", "(85) 99900-3908"), "+5585999003908");
  assert.equal(normalizePixKey("email", " Yuri@Exemplo.com "), "yuri@exemplo.com");
  assert.throws(() => normalizePixKey("cpf", "111.111.111-11"), /CPF inválido/);
  assert.throws(() => normalizePixKey("cnpj", "55.255.981/0001-01"), /CNPJ inválido/);
});

test("WhatsApp QR: queda com sessão encerrada pede QR; queda comum reconecta", async () => {
  const { LOGGED_OUT_CODES, backoffFor } = await import("@/lib/whatsapp/watchdog");
  const closed = parseEvo({ event: "connection.update", data: { instance: "x", state: "close", statusReason: 401 } });
  assert.equal(closed.connection, "close");
  assert.equal(closed.reason, 401);
  assert.ok(LOGGED_OUT_CODES.has(closed.reason!));
  const drop = parseEvo({ event: "CONNECTION_UPDATE", data: { state: "close", statusReason: 428 } });
  assert.ok(!LOGGED_OUT_CODES.has(drop.reason!));
  assert.equal(backoffFor(0), 5);
  assert.equal(backoffFor(99), 300, "espera máxima de 5 min entre tentativas");
});

test("Z-API: mensagens recebidas, enviadas pelo celular, status e conexão", async () => {
  const { parseWebhook: parseZ } = await import("@/lib/whatsapp/zapi");
  const txt = parseZ({ type: "ReceivedCallback", instanceId: "I1", messageId: "M1", phone: "5585999998888", fromMe: false, momment: 1700000000000, senderName: "Cliente", chatName: "Cliente", text: { message: "oi" } });
  assert.equal(txt.messages[0]?.body, "oi");
  assert.equal(txt.messages[0]?.direction, "in");
  assert.equal(txt.messages[0]?.wa_id, "5585999998888");
  assert.equal(txt.messages[0]?.sent_at, new Date(1700000000000).toISOString());
  const mine = parseZ({ type: "ReceivedCallback", messageId: "M2", phone: "5585999998888", fromMe: true, chatName: "Cliente", image: { imageUrl: "https://x.z-api.io/a.jpg", mimeType: "image/jpeg", caption: "foto" } });
  assert.equal(mine.messages[0]?.direction, "out");
  assert.equal(mine.messages[0]?.media_ref, "https://x.z-api.io/a.jpg");
  const ptv = parseZ({ type: "ReceivedCallback", messageId: "M3", phone: "55859", video: { videoUrl: "https://x/v.mp4", caption: "", mimeType: "video/mp4" } });
  assert.equal(ptv.messages[0]?.media_mime, "video/mp4;ptv");
  assert.equal(parseZ({ type: "ReceivedCallback", isGroup: true, messageId: "G", phone: "123-group", text: { message: "x" } }).messages.length, 0, "grupos ficam fora");
  const st = parseZ({ type: "MessageStatusCallback", status: "READ", ids: ["M1", "M2"] });
  assert.deepEqual(st.statuses, [{ external_id: "M1", status: "read" }, { external_id: "M2", status: "read" }]);
  assert.equal(parseZ({ type: "DisconnectedCallback", disconnected: true }).connection, "close");
  assert.equal(parseZ({ type: "ConnectedCallback", connected: true, phone: "5585" }).connection, "open");
});

test("Z-API: mensagem só com @lid fica marcada para juntar na conversa do número", async () => {
  const { parseWebhook: parseZ } = await import("@/lib/whatsapp/zapi");
  const mine = parseZ({ type: "ReceivedCallback", messageId: "L1", phone: "222200401526959@lid", chatLid: "222200401526959@lid", fromMe: true, text: { message: "oi" } });
  assert.equal(mine.messages[0]?.wa_id, "222200401526959");
  assert.equal(mine.messages[0]?.lid, "222200401526959");
  const hers = parseZ({ type: "ReceivedCallback", messageId: "L2", phone: "5585998381570", chatLid: "222200401526959@lid", text: { message: "oi" } });
  assert.equal(hers.messages[0]?.wa_id, "5585998381570", "com número de verdade, usa o número");
  assert.equal(hers.messages[0]?.lid, "222200401526959");
  const noSuffix = parseZ({ type: "ReceivedCallback", messageId: "L3", phone: "222200401526959", chatLid: "222200401526959@lid", fromMe: true, text: { message: "x" } });
  assert.equal(noSuffix.messages[0]?.wa_id, "222200401526959");
});

test("Apagar e editar no celular chegam como alteração (Z-API e Evolution)", async () => {
  const { parseWebhook: parseZ } = await import("@/lib/whatsapp/zapi");
  const del = parseZ({ type: "ReceivedCallback", messageId: "X9", phone: "5585999998888", fromMe: true, notification: "REVOKE" });
  assert.deepEqual(del.changes, [{ external_id: "X9", kind: "delete" }]);
  assert.equal(del.messages.length, 0, "não vira mensagem nova");
  const ed = parseZ({ type: "ReceivedCallback", messageId: "X8", phone: "5585999998888", fromMe: true, isEdit: true, text: { message: "texto novo" } });
  assert.deepEqual(ed.changes, [{ external_id: "X8", kind: "edit", body: "texto novo" }]);
  const evEdit = parseEvo({ event: "messages.edited", data: { key: { id: "E1" }, editedMessage: { conversation: "corrigido" } } });
  assert.deepEqual(evEdit.changes, [{ external_id: "E1", kind: "edit", body: "corrigido" }]);
  const evDel = parseEvo({ event: "MESSAGES_DELETE", data: { id: "E2", remoteJid: "5585@s.whatsapp.net", fromMe: true, status: "DELETED" } });
  assert.deepEqual(evDel.changes, [{ external_id: "E2", kind: "delete" }]);
});

import { splitReply, systemPrompt } from "@/lib/ai/agent";

test("agente de IA: quebra a resposta em até 3 mensagens e limpa markdown", () => {
  assert.deepEqual(splitReply("Oi! Tudo bem?\n\nTemos a **MT-03** sim."), ["Oi! Tudo bem?", "Temos a *MT-03* sim."]);
  assert.deepEqual(splitReply("a\n\nb\n\nc\n\nd"), ["a", "b", "c\n\nd"]);
  assert.deepEqual(splitReply("   "), []);
});

test("agente de IA: prompt traz instruções da empresa, memória e etapas", () => {
  const s = systemPrompt({ name: "Bia", prompt: "Vendemos motos Yamaha.", time_zone: "America/Fortaleza", auto_tags: true }, "Moto Center",
    { name: "Yuri", phone: "5585999990000", stage: "Novo", stages: ["Novo", "Ganho"], tags: ["MT-03"], value: 0, memory: ["Mora em Maracanaú"], summary: null, seller: null }, ["Ana"]);
  assert.match(s, /Você é Bia/);
  assert.match(s, /Vendemos motos Yamaha/);
  assert.match(s, /Mora em Maracanaú/);
  assert.match(s, /etapas disponíveis: Novo, Ganho/);
  assert.match(s, /Tom EXECUTIVO/);
  assert.match(s, /UMA pergunta por mensagem/);
  assert.match(s, /MT-03/);
});

import { checkReply, DEFAULT_RULES, rulesPrompt, stripEmojis, withinHours, withDefaults } from "@/lib/ai/rules";

test("filtro da IA: palavra proibida, preço proibido, desconto e emoji", () => {
  const r = { ...DEFAULT_RULES, forbidden_words: ["garantido", "aprovação"], price_policy: "proibido" as const, emojis: false };
  assert.deepEqual(checkReply("Boa noite, Yuri. Posso ajudar com a MT-03.", r), []);
  assert.ok(checkReply("Seu crédito está garantido!", r).some((x) => x.includes("garantido")));
  assert.ok(checkReply("A aprovacao é rápida", r).some((x) => x.includes("aprovação"))); // sem acento também pega
  assert.ok(checkReply("Ela sai por R$ 33.990", r).some((x) => x.includes("preço")));
  assert.ok(checkReply("Fica 12x de 2.890,00", r).length > 0);
  // Quilometragem, CEP, ano e telefone não são preço
  assert.deepEqual(checkReply("Ela está com 15.000 km, ano 2024, e fica na rua do CEP 60.135-000.", r), []);
  assert.deepEqual(checkReply("Me chama no 85 99999-0000 que te explico.", r), []);
  assert.ok(checkReply("Sai por 33 mil reais", r).length > 0);
  assert.ok(checkReply("Em 10x de 99,90 sem juros", r).length > 0);
  for (const t of ["Sai por 33.990", "Fica 150,00", "Faço em 10x de 99", "Entrada de 5 mil e o resto financiado", "R$33mil", "3 reais"]) assert.ok(checkReply(t, r).length > 0, t);
  for (const t of ["Motor de 300 cc com 2.500 km rodados", "São 5 mil km de garantia de fábrica", "Atendemos mais de 1.000 clientes", "Ano 2024, revisada"]) assert.deepEqual(checkReply(t, r), [], t);
  assert.ok(checkReply("Que ótimo 😄", r).some((x) => x.includes("emoji")));
  assert.equal(stripEmojis("Que ótimo 😄 Até já"), "Que ótimo Até já");
  assert.ok(checkReply("Consigo te dar um desconto de 10%", r).length > 0);
  const ok5 = { ...DEFAULT_RULES, max_discount_pct: 5 };
  assert.deepEqual(checkReply("Posso fazer 5% de desconto à vista", ok5), []);
  assert.ok(checkReply("Faço 8% de desconto", ok5).some((x) => x.includes("acima")));
});

test("filtro da IA: com preço liberado só aceita valores das informações", () => {
  const r = { ...DEFAULT_RULES, price_policy: "liberado" as const, knowledge: "MT-03 a partir de R$ 33.990\nFazer 250: R$ 22.490,00" };
  assert.deepEqual(checkReply("A MT-03 sai a partir de R$ 33.990.", r), []);
  assert.deepEqual(checkReply("A Fazer está R$ 22.490", r), []);
  assert.ok(checkReply("A MT-03 sai por R$ 31.500", r).some((x) => x.includes("31.500")));
});

test("regras da IA: prompt, padrão e horário", () => {
  const r = withDefaults({ goal: "pre_atendimento", forbidden_topics: ["juros"], required_questions: ["Qual modelo?"] });
  assert.equal(r.price_policy, "proibido");
  const p = rulesPrompt(r);
  assert.match(p, /PRÉ-ATENDIMENTO/);
  assert.match(p, /juros/);
  assert.match(p, /1\. Qual modelo\?/);
  const h = { ...r, hours: { ...r.hours, enabled: true, days: [1, 2, 3, 4, 5], start: "08:00", end: "18:00" } };
  assert.equal(withinHours(h, "America/Fortaleza", new Date("2026-10-26T13:00:00Z")), true); // seg 10h
  assert.equal(withinHours(h, "America/Fortaleza", new Date("2026-10-26T23:00:00Z")), false); // seg 20h
  assert.equal(withinHours(h, "America/Fortaleza", new Date("2026-10-25T13:00:00Z")), false); // domingo
});

import { classify, findProtocol, newCode, trackedUrl, withProtocol } from "@/lib/tracking/shared";
import { adFrom } from "@/lib/whatsapp/types";
import { parseWebhook as parseZapi } from "@/lib/whatsapp/zapi";

test("rastreio: canal de origem pelas UTMs e ids de clique", () => {
  assert.equal(classify({ utm_source: "facebook", utm_medium: "paid" }), "meta_ads");
  assert.equal(classify({ utm_source: "ig", utm_medium: "cpc" }), "meta_ads");
  assert.equal(classify({ fbclid: "abc" }), "meta_ads");
  assert.equal(classify({ utm_source: "instagram", utm_medium: "bio" }), "bio");
  assert.equal(classify({ utm_source: "instagram", utm_medium: "stories" }), "instagram");
  assert.equal(classify({ gclid: "x" }), "google");
  assert.equal(classify({ utm_source: "tiktok" }), "tiktok");
  assert.equal(classify({ referrer: "https://l.instagram.com/" }), "instagram");
  assert.equal(classify({}), "direto");
  assert.equal(classify({ kind: "site" }), "site");
});

test("rastreio: protocolo na mensagem do WhatsApp", () => {
  const code = newCode();
  assert.match(code, /^[A-Z0-9]{6}$/);
  const msg = withProtocol("Olá! Quero a MT-03", code);
  assert.equal(findProtocol(msg), code);
  assert.equal(findProtocol("oi, protocolo ab12cd"), "AB12CD");
  assert.equal(findProtocol("Olá, tudo bem?"), null);
  assert.equal(trackedUrl("https://x.app", "bio", { utm_source: "instagram", utm_campaign: "{{campaign.name}}", utm_content: "" }), "https://x.app/r/bio?utm_source=instagram&utm_campaign={{campaign.name}}");
});

test("rastreio: anúncio de clique para o WhatsApp (Meta oficial e Z-API)", () => {
  assert.deepEqual(adFrom({ source_id: "1203", source_type: "ad", source_url: "https://fb.me/x", headline: "MT-03 0km", ctwa_clid: "Ab1" }),
    { source_id: "1203", source_url: "https://fb.me/x", source_type: "ad", title: "MT-03 0km", body: null, ctwa_clid: "Ab1" });
  assert.equal(adFrom({ title: "só título" }), null);
  const z = parseZapi({ type: "ReceivedCallback", phone: "5585999990000", messageId: "M1", fromMe: false, momment: 1761350000000, text: { message: "Oi" },
    externalAdReply: { title: "Promo MT-03", sourceId: "999", sourceUrl: "https://fb.me/ad", ctwaClid: "CLID" } });
  assert.equal(z.messages[0]?.ad?.source_id, "999");
  assert.equal(z.messages[0]?.ad?.ctwa_clid, "CLID");
});

import { buildEvent } from "@/lib/meta-ads";
import { resolveAd } from "@/lib/meta-ads/report";

test("pixel: evento de Compra com dados criptografados e modo certo", () => {
  const base = { eventName: "Purchase" as const, eventKey: "purchase:1", value: 2500, currency: "BRL", at: new Date("2026-10-25T12:00:00Z"),
    lead: { id: "11111111-1111-1111-1111-111111111111", name: "Yuri Farias", phone: "5585999990000", email: null }, wabaId: null, pageId: null };
  const px = buildEvent({ ...base, origin: { source_type: "link", ctwa_clid: null, fbclid: "IwAR1", clickAt: "2026-10-24T10:00:00Z" } });
  assert.equal(px.mode, "pixel");
  const u = px.event.user_data as Record<string, unknown>;
  assert.equal((u.ph as string[])[0]!.length, 64); // SHA-256, nunca o telefone puro
  assert.ok(!JSON.stringify(px.event).includes("5585999990000"));
  assert.ok(!JSON.stringify(px.event).includes("Yuri"));
  assert.equal(u.fbc, `fb.1.${new Date("2026-10-24T10:00:00Z").getTime()}.IwAR1`);
  assert.deepEqual(px.event.custom_data, { currency: "BRL", value: 2500 });
  assert.equal(px.event.event_id, "purchase:1");
  const wa = buildEvent({ ...base, wabaId: "777", origin: { source_type: "anuncio_whatsapp", ctwa_clid: "CLID", fbclid: null, clickAt: null } });
  assert.equal(wa.mode, "whatsapp_ctwa");
  assert.equal(wa.event.action_source, "business_messaging");
  assert.equal((wa.event.user_data as Record<string, unknown>).ctwa_clid, "CLID");
});

test("anúncio do lead: id do anúncio, {{ad.id}} na UTM ou nome", () => {
  const byName = new Map([["video mt-03", "120001"]]);
  const known = new Set(["120001", "120002"]);
  assert.equal(resolveAd({ lead_id: "a", ad_id: "120002", utm_term: null, utm_content: null, ad_title: null }, byName, known), "120002");
  assert.equal(resolveAd({ lead_id: "a", ad_id: null, utm_term: "120009876", utm_content: "x", ad_title: null }, byName, known), "120009876");
  assert.equal(resolveAd({ lead_id: "a", ad_id: null, utm_term: null, utm_content: "Video MT-03", ad_title: null }, byName, known), "120001");
  assert.equal(resolveAd({ lead_id: "a", ad_id: null, utm_term: null, utm_content: "bio", ad_title: null }, byName, known), null);
});

import { billingMessage } from "@/lib/platform/billing-message";

test("parceiros: mensagem de cobrança no grupo", () => {
  const m = billingMessage("Moto Center", { value: 197, dueDate: "2026-11-05", invoiceUrl: "https://www.asaas.com/i/abc" }, "due", "23793.38128 60000.000003 00000.000400 1 99990000019700", "00020101021226...6304ABCD");
  assert.match(m, /Hoje \(05\/11\/2026\) vence/);
  assert.match(m, /R\$\s?197,00/);
  assert.match(m, /Linha digitável/);
  assert.match(m, /Pix copia e cola/);
  assert.match(m, /asaas\.com\/i\/abc/);
  const late = billingMessage("Moto Center", { value: 197, dueDate: "2026-11-05" }, "overdue", null, null);
  assert.match(late, /venceu em 05\/11\/2026/);
  assert.ok(!late.includes("Linha digitável"));
});

import { brandCss, cleanDomain, isApex, palette } from "@/lib/branding/shared";

test("marca: tons da cor, CSS e domínio", () => {
  const p = palette("#16a34a");
  assert.equal(p["--brand-500"], "22 163 74");
  assert.ok(p["--brand-50"]!.split(" ").every((n) => Number(n) > 200)); // bem clarinho
  assert.equal(brandCss("#2563eb"), ""); // cor padrão: nada a sobrescrever
  assert.match(brandCss("#16a34a"), /--brand-500:22 163 74/);
  assert.equal(brandCss("vermelho"), "");
  assert.equal(cleanDomain(" https://CRM.MotoCenter.com.br/login "), "crm.motocenter.com.br");
  assert.equal(cleanDomain("sem ponto"), null);
  assert.equal(isApex("motocenter.com.br"), true);
  assert.equal(isApex("crm.motocenter.com.br"), false);
  assert.equal(isApex("motocenter.com"), true);
  assert.equal(isApex("app.motocenter.com"), false);
});

import { AutomationBody, matchesKeywords, renderVars, TEMPLATES as AUTO_TEMPLATES, waitMs } from "@/lib/automations/schema";

test("automações: variáveis, palavras-chave, espera e modelos", () => {
  const v = { name: "Yuri Farias", phone: "5585999990000", stage: "Negociação", value: 2500, seller: "Ana", org: "Moto Center" };
  assert.equal(renderVars("Olá, {{primeiro_nome}}! Aqui é da {{empresa}}.", v), "Olá, Yuri! Aqui é da Moto Center.");
  assert.match(renderVars("Valor {{valor}} com {{vendedor}}", v), /R\$\s?2\.500,00 com Ana/);
  assert.equal(renderVars("Oi, {{primeiro_nome}}!", { ...v, name: "+5585999990000" }), "Oi!");
  assert.equal(renderVars("{{desconhecida}}", v), "{{desconhecida}}");
  assert.ok(matchesKeywords("Qual o PRECO da moto?", ["preço"]));
  assert.ok(matchesKeywords("qualquer coisa", []));
  assert.ok(!matchesKeywords("bom dia", ["preço", "valor"]));
  assert.equal(waitMs({ amount: 2, unit: "hours" }), 7_200_000);
  for (const t of AUTO_TEMPLATES) {
    const steps = t.body.steps.map((s) => (s.type === "assign" && !s.user_ids.length ? { ...s, user_ids: ["11111111-1111-4111-8111-111111111111"] } : s));
    assert.ok(AutomationBody.safeParse({ ...t.body, steps, enabled: false }).success, t.id);
  }
});

// ---------------------------------------------------------------------------------------------
// Análise de crédito
// ---------------------------------------------------------------------------------------------
import { bankStatus, CREDIT_DEFAULTS, CreditSettings as CreditSettingsSchema, customerGuidance, decide, installment as creditInstallment, isCpf, maskCpf, overallFromBanks, parseBanks } from "@/lib/credit/shared";

test("crédito: CPF, máscara e parcela (tabela Price)", () => {
  assert.equal(isCpf("529.982.247-25"), true);
  assert.equal(isCpf("111.111.111-11"), false);
  assert.equal(isCpf("123"), false);
  assert.equal(maskCpf("52998224725"), "***.982.247-**");
  assert.equal(creditInstallment(30000, 0, 30), 1000);
  assert.equal(creditInstallment(30000, 2, 48), 978.06); // 600 / (1 - 1,02^-48)
  assert.equal(creditInstallment(0, 2, 48), 0);
});

test("crédito: regra da loja (score + parcela x renda)", () => {
  const s = { ...CREDIT_DEFAULTS, min_score: 600, review_score: 400, max_income_pct: 30, monthly_rate: 2 };
  const input = { cpf: "52998224725", income: 6000, vehicle_value: 35000, down_payment: 5000, months: 48 };
  const none = { band: null, capacity: null, status: null, reasons: [] };
  assert.equal(decide(s, input, { ...none, score: 720 }).status, "aprovado");
  assert.equal(decide(s, input, { ...none, score: 500 }).status, "analise");
  assert.equal(decide(s, input, { ...none, score: 300 }).status, "reprovado");
  assert.equal(decide(s, input, { ...none, score: null }).status, "analise");
  // Parcela (~978) acima de 30% de uma renda de 2.000: aprovado vira "em análise"
  const tight = decide(s, { ...input, income: 2000 }, { ...none, score: 800 });
  assert.equal(tight.status, "analise");
  assert.ok(tight.reasons.some((r) => r.includes("% da renda")));
  // Sistema externo que já decide manda na decisão
  assert.equal(decide(s, input, { ...none, score: 300, status: "aprovado" }).status, "aprovado");
});

test("crédito: a IA dá o resultado ao cliente sem expor score nem 'reprovado'", () => {
  const ok1 = customerGuidance("aprovado", { handoff: true, bank: "Santander" });
  assert.ok(ok1.includes("PRÉ-APROVADO") && ok1.includes("Santander") && ok1.includes("fechar"));
  assert.ok(!customerGuidance("aprovado", { handoff: false }).includes("especialista já recebeu"));
  const no = customerGuidance("reprovado", { handoff: true });
  assert.ok(no.includes('Nunca diga "reprovado"') && no.includes("analisar_credito de novo") && no.includes("entrada maior"));
  assert.ok(customerGuidance("analise", { handoff: true, pending: true }).includes("você mesma avisa"));
  assert.ok(customerGuidance("analise", { handoff: true, incomeIssue: true }).includes("parcela ficou alta"));
});

test("crédito: resposta dos bancos em formatos diferentes", () => {
  const banks = parseBanks({ bancos: [
    { banco: "Santander", status: "Aprovado", parcela: "1.290,50", taxa: 1.89, prazo: 48 },
    { bank: "BV", resultado: "recusado", motivo: "renda insuficiente" },
    { instituicao: "PAN", situacao: "pendente" },
    { banco: "Itaú", aprovado: true, valor_parcela: 1310.2 },
  ] });
  assert.equal(banks.length, 4);
  assert.deepEqual(banks.map((b) => b.status), ["aprovado", "reprovado", "analise", "aprovado"]);
  assert.equal(banks[0]!.parcela, 1290.5);
  assert.equal(banks[3]!.parcela, 1310.2);
  assert.equal(banks[1]!.mensagem, "renda insuficiente");
  assert.equal(overallFromBanks(banks), "aprovado");
  assert.equal(overallFromBanks(banks.filter((b) => b.status === "reprovado")), "reprovado");
  assert.equal(overallFromBanks([banks[1]!, banks[2]!]), "analise");
  assert.equal(overallFromBanks([]), null);
  assert.equal(bankStatus("NÃO"), "reprovado");
  assert.equal(bankStatus("pré-aprovado"), "aprovado");
});

test("crédito: configuração exige bancos e endereço na opção Bancos", () => {
  assert.equal(CreditSettingsSchema.safeParse({ ...CREDIT_DEFAULTS, enabled: true, provider: "bancos", webhook_url: "https://x.com/api", banks: [] }).success, false);
  assert.equal(CreditSettingsSchema.safeParse({ ...CREDIT_DEFAULTS, enabled: true, provider: "bancos", webhook_url: null, banks: ["Santander"] }).success, false);
  assert.equal(CreditSettingsSchema.safeParse({ ...CREDIT_DEFAULTS, enabled: false, provider: "bancos", webhook_url: null, banks: [] }).success, true); // salvar pela metade
  assert.equal(CreditSettingsSchema.safeParse({ ...CREDIT_DEFAULTS, provider: "bancos", webhook_url: "https://x.com/api", banks: ["Santander", "BV"] }).success, true);
  assert.equal(CreditSettingsSchema.safeParse({ ...CREDIT_DEFAULTS, provider: "webhook", webhook_url: "http://x.com" }).success, false);
  assert.equal(CreditSettingsSchema.safeParse({ ...CREDIT_DEFAULTS, review_score: 700, min_score: 600 }).success, false);
  assert.equal(CreditSettingsSchema.safeParse({ ...CREDIT_DEFAULTS, enabled: true, provider: "manual" }).success, false);
  assert.equal(CreditSettingsSchema.safeParse({ ...CREDIT_DEFAULTS, notify_phone: "85 9999" }).success, false);
  assert.equal(CreditSettingsSchema.parse({ ...CREDIT_DEFAULTS, notify_phone: "+55 (85) 99999-0000" }).notify_phone, "5585999990000");
});

test("crédito: 'Não aprovado' é recusado, CPF some dos textos, valor do cliente pode ser repetido", async () => {
  const { wordStatus, scrubCpf } = await import("@/lib/credit/shared");
  assert.equal(wordStatus("Não aprovado"), "reprovado");
  assert.equal(wordStatus("NAO APROVADO"), "reprovado");
  assert.equal(wordStatus("Aprovado com ressalvas"), "aprovado");
  assert.equal(wordStatus("em processamento"), null);
  assert.equal(wordStatus(false), "reprovado");
  assert.equal(scrubCpf("Cliente CPF 529.982.247-25, renda 5 mil"), "Cliente CPF [CPF], renda 5 mil");
  assert.equal(scrubCpf("cpf 52998224725"), "cpf [CPF]");
  const r = { ...DEFAULT_RULES, price_policy: "proibido" as const };
  assert.deepEqual(checkReply("Perfeito, com entrada de R$ 5.000 fica ótimo.", r, "tenho R$ 5.000 de entrada"), []);
  assert.ok(checkReply("A moto sai por R$ 33.990.", r, "tenho R$ 5.000 de entrada").length > 0);
});

test("crédito grátis: pré-análise da loja (entrada, renda, nome) e entrada sugerida", async () => {
  const { preAnalysis, financeable } = await import("@/lib/credit/shared");
  const s = { ...CREDIT_DEFAULTS, max_income_pct: 30, monthly_rate: 2, min_income: 1500, min_down_pct: 10, accept_negative: false };
  const base = { income: 4000, vehicle_value: 18900, down_payment: 3000, months: 48 };
  assert.equal(CREDIT_DEFAULTS.provider, "ia"); // padrão: sem custo
  assert.equal(preAnalysis(s, base, "nao").status, "aprovado");
  const neg = preAnalysis(s, base, "sim");
  assert.equal(neg.status, "reprovado"); assert.equal(neg.issue, "negativado");
  assert.equal(preAnalysis({ ...s, accept_negative: true }, base, "sim").status, "aprovado");
  assert.equal(preAnalysis(s, { ...base, income: 1000 }, "nao").issue, "renda");
  const lowDown = preAnalysis(s, { ...base, down_payment: 500 }, "nao");
  assert.equal(lowDown.status, "analise"); assert.equal(lowDown.issue, "entrada");
  assert.equal(lowDown.suggestedDown, 2000); // 10% de 18.900 = 1.890 → arredonda para 2.000
  // Parcela alta: entrada sugerida faz a parcela caber em 30% da renda
  const tight = preAnalysis(s, { income: 2000, vehicle_value: 30000, down_payment: 3000, months: 48 }, "nao");
  assert.equal(tight.issue, "parcela");
  assert.ok(tight.suggestedParcel! <= 600 + 0.01 && tight.suggestedDown! % 500 === 0, JSON.stringify(tight));
  assert.ok(Math.abs(financeable(978.06, 2, 48) - 30000) < 1);
  assert.ok(preAnalysis(s, base, "nao_sabe").reasons.some((r) => r.includes("não sabe")));
});

test("crédito: resumo da manhã põe os pré-aprovados primeiro", async () => {
  const { buildDigest } = await import("@/lib/credit/digest");
  const row = (lead: string, status: string, reasons: string[] = []) => ({ lead, phone: "5585999990000", status, provider: "ia", reasons, banks: [], vehicle_value: 18900, down_payment: 3000, months: 48, installment: 520, conversation_id: "c1" });
  const t = buildDigest([row("Ana", "reprovado", ["nome negativado (a loja não aceita)"]), row("Bruno", "aprovado"), row("Caio", "analise", ["entrada de 3% (mínimo 10%)"])], "https://app");
  assert.ok(t.indexOf("Bruno") < t.indexOf("Caio") && t.indexOf("Caio") < t.indexOf("Ana"));
  assert.ok(t.includes("✅ 1 pré-aprovado") && t.includes("❌ 1 não aprovado") && t.includes("https://app/inbox?c=c1"));
  assert.ok(t.includes("nome negativado"));
});

// ---------------------------------------------------------------------------------------------
// Automações em canvas (estilo n8n)
// ---------------------------------------------------------------------------------------------
test("automações: fluxo em canvas — saídas, validação e conversão das antigas", async () => {
  const { graphIssues, linearToGraph, portsOf, graphSteps, AutomationBody, TEMPLATES } = await import("@/lib/automations/schema");
  assert.deepEqual(portsOf({ type: "condition", field: "business_hours", value: null }).map((p) => p.id), ["yes", "no"]);
  assert.deepEqual(portsOf({ type: "wait_reply", amount: 1, unit: "days" }).map((p) => p.id), ["replied", "timeout"]);
  assert.deepEqual(portsOf({ type: "send_message", text: "x" }).map((p) => p.id), ["out"]);
  assert.deepEqual(portsOf({ type: "reply_options", amount: 1, unit: "days", use_ai: true, options: [{ id: "o1", label: "Sim", keywords: [] }, { id: "o2", label: "Não", keywords: [] }] }).map((p) => p.id), ["o1", "o2", "other", "timeout"]);
  const g = linearToGraph([{ type: "send_message", text: "Oi" }, { type: "condition", field: "business_hours", value: null }, { type: "add_note", text: "x" }]);
  assert.equal(g.nodes.length, 4);
  assert.deepEqual(g.edges.map((e) => `${e.from}:${e.port}>${e.to}`), ["trigger:out>n1", "n1:out>n2", "n2:yes>n3"]);
  assert.deepEqual(graphIssues(g), []);
  assert.equal(graphSteps(g).length, 3);
  // Erros comuns
  assert.ok(graphIssues({ nodes: [{ id: "trigger", x: 0, y: 0, step: null }], edges: [] }).includes("Adicione pelo menos uma ação"));
  assert.ok(graphIssues({ ...g, edges: g.edges.filter((e) => e.from !== "trigger") }).includes("Ligue o gatilho na primeira ação"));
  assert.ok(graphIssues({ ...g, edges: [...g.edges, { from: "n1", port: "out", to: "n3" }] }).includes("Cada saída liga em um bloco só"));
  assert.ok(graphIssues({ ...g, edges: [...g.edges, { from: "n1", port: "yes", to: "n3" }] }).includes("Conexão numa saída inválida"));
  assert.ok(graphIssues({ ...g, edges: [...g.edges, { from: "n3", port: "out", to: "trigger" }] }).includes("Nada pode ligar de volta no gatilho"));
  // Loop sem espera é recusado; com espera, pode
  assert.ok(graphIssues({ ...g, edges: [...g.edges, { from: "n3", port: "out", to: "n1" }] }).some((x) => x.includes("bloco de espera")));
  const withWait = { nodes: [...g.nodes, { id: "w", x: 0, y: 0, step: { type: "wait" as const, amount: 1, unit: "days" as const } }], edges: [...g.edges, { from: "n3", port: "out", to: "w" }, { from: "w", port: "out", to: "n1" }] };
  assert.deepEqual(graphIssues(withWait), []);
  // "Esperar horário comercial" não vale como espera num loop (em horário comercial ele passa direto)
  const withBiz = { nodes: [...g.nodes, { id: "w", x: 0, y: 0, step: { type: "wait_business" as const } }], edges: [...g.edges, { from: "n3", port: "out", to: "w" }, { from: "w", port: "out", to: "n1" }] };
  assert.ok(graphIssues(withBiz).some((x) => x.includes("bloco de espera")));
  // Corpo salvo: fluxo válido passa; sem ações não
  const base = { name: "x", enabled: true, trigger: { type: "won" as const }, steps: [], once_per_lead: true, stop_on_reply: false };
  assert.equal(AutomationBody.safeParse({ ...base, graph: g }).success, true);
  assert.equal(AutomationBody.safeParse({ ...base, graph: null }).success, false);
  assert.equal(AutomationBody.safeParse({ ...base, steps: [{ type: "add_note", text: "x" }] }).success, true); // automação antiga continua valendo
  // Modelos novos são fluxos válidos
  for (const t of TEMPLATES.filter((x) => x.body.graph)) assert.deepEqual(graphIssues(t.body.graph!), [], t.id);
  assert.equal(AutomationBody.safeParse({ ...base, graph: { ...g, nodes: [...g.nodes, { id: "n9", x: 0, y: 0, step: { type: "split", percent_a: 100 } }] } }).success, false);
});

test("Pix Nexo: taxa da plataforma — R$ 0,10 no 1º mês da loja, depois R$ 1,00", async () => {
  const { feeFor } = await import("@/lib/payments/fees");
  const s = { firstCents: 10, afterCents: 100, firstDays: 30 };
  const created = new Date("2026-10-01T12:00:00Z");
  assert.equal(feeFor(s, created, new Date("2026-10-15T12:00:00Z"), 15000), 10);   // dia 14: R$ 0,10
  assert.equal(feeFor(s, created, new Date("2026-10-31T11:59:00Z"), 15000), 10);   // ainda dentro dos 30 dias
  assert.equal(feeFor(s, created, new Date("2026-11-01T12:00:00Z"), 15000), 100);  // depois: R$ 1,00
  assert.equal(feeFor(s, created, new Date("2026-12-01T12:00:00Z"), 150), 75);     // venda de R$ 1,50: no máximo metade
  assert.equal(feeFor({ ...s, afterCents: 0 }, created, new Date("2026-12-01T12:00:00Z"), 15000), 0);
});

test("Pix Nexo: documento da loja aparece mascarado", async () => {
  const { maskDoc } = await import("@/lib/payments/fees");
  assert.equal(maskDoc("12345678901"), "***.456.789-**");
  assert.equal(maskDoc("12.345.678/0001-95"), "12.345.678/0001-**");
});

test("Reunião: lembretes do dia (6h, 12h) e 30 min antes, pulando os que já passaram", async () => {
  const { reminderTimes, DEFAULT_MEETING, renderMeeting } = await import("@/lib/meetings-shared");
  const tz = "America/Sao_Paulo";
  const start = new Date("2026-11-05T18:00:00Z"); // 15h em Brasília
  const atNight = reminderTimes(DEFAULT_MEETING.reminders, start, tz, new Date("2026-11-04T23:00:00Z"));
  assert.deepEqual(atNight.map((x) => x.at.toISOString()), ["2026-11-05T09:00:00.000Z", "2026-11-05T15:00:00.000Z", "2026-11-05T17:30:00.000Z"]);
  const at13h = reminderTimes(DEFAULT_MEETING.reminders, start, tz, new Date("2026-11-05T16:00:00Z"));
  assert.deepEqual(at13h.map((x) => x.at.toISOString()), ["2026-11-05T17:30:00.000Z"]);
  const t = renderMeeting("Oi, {{primeiro_nome}}! Às {{hora}}: {{link}}", { name: "Ana Souza", start, tz, link: "https://meet.google.com/abc", seller: "Yuri", org: "X" });
  assert.equal(t, "Oi, Ana! Às 15h: https://meet.google.com/abc");
});

test("Horário comercial editável: dias, sábado meio período e expediente que vira a noite", async () => {
  const { inHours, msUntilOpen, DEFAULT_HOURS } = await import("@/lib/business-hours");
  const h = DEFAULT_HOURS;
  assert.equal(inHours(h, new Date("2026-11-04T13:00:00Z")), true);   // quarta 10h
  assert.equal(inHours(h, new Date("2026-11-04T22:00:00Z")), false);  // quarta 19h
  assert.equal(inHours(h, new Date("2026-11-07T14:00:00Z")), true);   // sábado 11h
  assert.equal(inHours(h, new Date("2026-11-07T16:00:00Z")), false);  // sábado 13h
  assert.equal(inHours(h, new Date("2026-11-08T13:00:00Z")), false);  // domingo
  assert.equal(msUntilOpen(h, new Date("2026-11-04T22:00:00Z")), 13 * 3_600_000); // quarta 19h → quinta 8h
  const night = { ...h, days: h.days.map(() => ({ on: true, start: "18:00", end: "02:00" })) };
  assert.equal(inHours(night, new Date("2026-11-05T03:30:00Z")), true);  // 00h30
  assert.equal(inHours(night, new Date("2026-11-05T13:00:00Z")), false); // 10h
});

test("Automações: palavra-chave entende erro de digitação e escrita pelo som", async () => {
  const { matchesKeywords, matchOption } = await import("@/lib/automations/schema");
  assert.equal(matchesKeywords("qual o presso?", ["preço"]), true);
  assert.equal(matchesKeywords("kero agendar", ["quero agendar"]), true);
  assert.equal(matchesKeywords("simmm", ["sim"]), true);
  assert.equal(matchesKeywords("QUANTO CUSTA", ["quanto custa"]), true);
  assert.equal(matchesKeywords("agora nao posso", ["sim"]), false);
  assert.equal(matchesKeywords("sem interesse", ["sim"]), false);
  assert.equal(matchesKeywords("na hora", ["não"]), false);
  assert.equal(matchesKeywords("naum quero", ["não"]), false); // "naum" é curto demais para arriscar; a IA cobre
  const opts = [{ id: "o1", label: "Sim", keywords: ["sim", "quero", "pode ser", "bora"] }, { id: "o2", label: "Não", keywords: ["não", "nao", "sem interesse", "agora não"] }];
  assert.equal(matchOption("pode sr sim", opts)?.id, "o1");
  assert.equal(matchOption("sem interese obrigado", opts)?.id, "o2");
  assert.equal(matchOption("qual o endereço?", opts), null);
});

test("Portais: lê o lead da OLX (chat), da Webmotors e de formulários", async () => {
  const { parseInbound, normPhone } = await import("@/lib/portals");
  const olx = parseInbound({ chatId: "c1", message: "Ainda está disponível?", senderType: "account", email: "a@b.com", name: "Ana", phone: "(85) 99999-0000", messageTimestamp: "2026-10-31T10:00:00.000", messageId: "m1", origin: "buyer", listId: "123" });
  assert.equal(olx.name, "Ana"); assert.equal(olx.phone, "5585999990000"); assert.equal(olx.chatId, "c1"); assert.equal(olx.messageId, "m1"); assert.equal(olx.fromSeller, false);
  const wm = parseInbound({ lead: { nome: "Bruno", telefone: "11 98888-7777", email: "b@c.com", mensagem: "Aceita troca?", veiculo: { marca: "Honda", modelo: "Civic", ano: "2020", preco: "R$ 98.900,00" } } });
  assert.equal(wm.name, "Bruno"); assert.equal(wm.phone, "5511988887777"); assert.equal(wm.vehicle, "Honda Civic 2020"); assert.equal(wm.price, 98900);
  assert.equal(normPhone("12345"), null);
  assert.equal(parseInbound({}).name, "Lead do portal");
});

// ---------------- Disparos ----------------
import { durationLabel, estimateCost, idleBefore, jitter, planSteps, renderVars as bcRender, templateParamValues } from "../src/lib/broadcasts";

test("Disparo: custo de marketing em reais pela tabela da Meta (Brasil)", () => {
  const c = estimateCost(["5585999990000", "5511988887777", "14155550100"], "MARKETING", "BRL");
  assert.equal(c.brazil, 2);
  assert.equal(c.otherCountry, 1);
  assert.equal(c.unit, 0.3217);
  assert.equal(c.total, 0.64);
});

test("Disparo: custo em dólar e utilidade", () => {
  const c = estimateCost(Array.from({ length: 1000 }, () => "5585999990000"), "UTILITY", "USD");
  assert.equal(c.total, 6.8);
});

test("Disparo: moeda desconhecida não inventa valor", () => {
  const c = estimateCost(["5585999990000"], "MARKETING", null);
  assert.equal(c.total, null);
  assert.equal(c.currency, null);
});

test("Disparo: variáveis de nome", () => {
  assert.equal(bcRender("Oi {{primeiro_nome}}, tudo bem? {{nome}}", "Maria Clara Souza"), "Oi Maria, tudo bem? Maria Clara Souza");
  assert.equal(bcRender("Oi {{ nome }}!", null), "Oi!");
  assert.deepEqual(templateParamValues([{ kind: "first_name" }, { kind: "text", value: "20%" }], "João Pedro"), ["João", "20%"]);
  assert.deepEqual(templateParamValues([{ kind: "name" }], null), ["cliente"]);
});

test("Disparo: texto vira legenda da primeira foto/vídeo", () => {
  assert.deepEqual(planSteps(true, [{ kind: "audio" }, { kind: "image" }]), [{ kind: "media", index: 0, withText: false }, { kind: "media", index: 1, withText: true }]);
  assert.deepEqual(planSteps(true, [{ kind: "audio" }]), [{ kind: "media", index: 0, withText: false }, { kind: "text" }]);
  assert.deepEqual(planSteps(true, []), [{ kind: "text" }]);
  assert.deepEqual(planSteps(false, [{ kind: "video" }]), [{ kind: "media", index: 0, withText: false }]);
});

test("Disparo: ritmo com variação e previsão de duração", () => {
  assert.equal(jitter(30, 0), 18);
  assert.equal(jitter(30, 1), 42);
  assert.equal(jitter(0, 0.5), 0);
  assert.equal(durationLabel(120, 30), "cerca de 1h");
  assert.equal(durationLabel(10, 0), "cerca de 1 minuto");
});

test("Disparo: parado há N meses", () => {
  assert.equal(idleBefore(null), null);
  assert.equal(idleBefore({ amount: 2, unit: "month" }, new Date("2026-11-08T12:00:00Z"))?.slice(0, 10), "2026-09-08");
  assert.equal(idleBefore({ amount: 2, unit: "week" }, new Date("2026-11-08T12:00:00Z"))?.slice(0, 10), "2026-10-25");
  assert.equal(idleBefore({ amount: 5, unit: "day" }, new Date("2026-11-08T12:00:00Z"))?.slice(0, 10), "2026-11-03");
});

// ---------- Automações do Instagram ----------
import { buttonPayload, flowProblems, matchesKeywords as igMatch, normalizeText, parsePayload } from "@/lib/ig-flows";

test("Instagram: palavra do comentário ignora maiúscula, acento e pontuação", () => {
  assert.equal(normalizeText("  Séguir!!  "), "seguir");
  assert.ok(igMatch("eu QUERO muito!!!", ["quero"]));
  assert.ok(igMatch("Séguir 🙌", ["SEGUIR"]));
  assert.ok(igMatch("quero o link", ["o link"]));
  assert.ok(!igMatch("queroooo", ["quero"]), "palavra inteira, não pedaço");
  assert.ok(!igMatch("não tenho interesse", ["quero", "link"]));
  assert.ok(igMatch("qualquer coisa", []), "sem palavra, todo comentário dispara");
  assert.ok(igMatch("", []));
});

test("Instagram: carga do botão vai e volta, e lixo é recusado", () => {
  const id = "3f2b6c1e-8a4d-4c2b-9f10-7e6d5c4b3a21";
  assert.deepEqual(parsePayload(buttonPayload(id, 3)), { runId: id, step: 3 });
  assert.equal(parsePayload("igf:abc:1"), null);
  assert.equal(parsePayload(`igf:${id}:999`), null);
  assert.equal(parsePayload(undefined), null);
  assert.equal(parsePayload("COMECAR"), null);
});

test("Instagram: o que falta para ligar o fluxo", () => {
  const base = { post_mode: "any" as const, post_media: null, post_at: null, post_media_id: null, post_status: "none" as const,
    steps: [{ text: "Oi", button: "Quero", requireFollow: false }], final_text: "Aqui", final_button: "Abrir", final_url: "https://exemplo.com/p" };
  assert.deepEqual(flowProblems(base), []);
  assert.ok(flowProblems({ ...base, final_url: "http://exemplo.com" }).length === 1, "link precisa ser https");
  assert.ok(flowProblems({ ...base, steps: [] }).some((p) => p.includes("pelo menos uma")));
  assert.ok(flowProblems({ ...base, steps: [{ text: "Oi", button: " ", requireFollow: false }] }).some((p) => p.includes("botão")));
  assert.equal(flowProblems({ ...base, post_mode: "schedule" }).length, 2, "agendar exige arquivo e data");
  assert.deepEqual(flowProblems({ ...base, post_mode: "schedule", post_status: "published" }), [], "já publicada não exige mais nada");
  assert.ok(flowProblems({ ...base, post_mode: "existing" }).some((p) => p.includes("Escolha a publicação")));
});

// ------------------------------------------------------------------------------------------
// Leitura automática de conversas (IA)
// ------------------------------------------------------------------------------------------
import { canMove, guessStages, parseReaderResult, readerWithDefaults } from "@/lib/ai/reader-shared";

test("leitura ia: lê o JSON da IA, mesmo com texto em volta", () => {
  const r = parseReaderResult('```json\n{"situacao":"venda","indicacao":true,"motivo":"Cliente pagou o sinal pelo Pix","confianca":92}\n```');
  assert.deepEqual(r, { situacao: "venda", indicacao: true, motivo: "Cliente pagou o sinal pelo Pix", confianca: 92 });
  assert.equal(parseReaderResult('{"situacao":"qualquer","confianca":"80"}')?.situacao, "nenhuma");
  assert.equal(parseReaderResult("sem json"), null);
  assert.match(parseReaderResult('{"situacao":"negociacao","motivo":"CPF 123.456.789-00 enviado","confianca":150}')!.motivo, /\*\*\*/);
  assert.equal(parseReaderResult('{"situacao":"negociacao","confianca":150}')!.confianca, 100);
});

test("leitura ia: regras de movimentação no funil", () => {
  const open = (id: string, position: number) => ({ id, kind: "open" as const, position });
  const won = { id: "w", kind: "won" as const, position: 9 };
  const lost = { id: "l", kind: "lost" as const, position: 10 };
  const o = { situation: "negociacao" as const, inboundSinceStageChange: false, fichaStageIds: ["fa", "fn"] };
  assert.equal(canMove(open("novo", 0), open("neg", 2), o), true); // para frente
  assert.equal(canMove(open("neg", 2), open("novo", 0), o), false); // nunca para trás
  assert.equal(canMove(open("neg", 2), won, { ...o, situation: "venda" }), true);
  assert.equal(canMove(won, lost, { ...o, situation: "perdido" }), false); // venda feita não sai
  assert.equal(canMove(lost, open("neg", 2), o), false); // perdido sem mensagem nova fica
  assert.equal(canMove(lost, open("neg", 2), { ...o, inboundSinceStageChange: true }), true); // cliente voltou
  assert.equal(canMove(open("fa", 4), open("fn", 3), { ...o, situation: "ficha_negada" }), true); // troca entre fichas
  assert.equal(canMove(open("neg", 2), open("neg", 2), o), false);
});

test("leitura ia: sugere etapas pelo nome e completa configuração antiga", () => {
  const g = guessStages([
    { id: "1", name: "Novo lead", kind: "open" }, { id: "2", name: "Em Negociação", kind: "open" },
    { id: "3", name: "Ficha aprovada", kind: "open" }, { id: "4", name: "Ficha reprovada", kind: "open" },
    { id: "5", name: "Venda feita", kind: "won" }, { id: "6", name: "Perdido", kind: "lost" },
  ]);
  assert.deepEqual(g, { negociacao: "2", ficha_aprovada: "3", ficha_negada: "4", venda: "5", perdido: "6" });
  const s = readerWithDefaults({ enabled: true, rules: { ad_tag: "ADS" } });
  assert.equal(s.rules.ad_tag, "ADS");
  assert.equal(s.rules.referral_tag, "Indicação");
  assert.equal(s.rules.situations.venda.tag, "Venda feita");
  assert.equal(s.idle_minutes, 30);
});

// ------------------------------------------------------------------------------------------
// Central de Autonomia
// ------------------------------------------------------------------------------------------
import { classifyFix, clip, fingerprint as opsFingerprint, grade as opsGrade, maxLevel, sanitize as opsSanitize } from "@/lib/ops/shared";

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

test("autonomia: nível da correção decidido pelo que ela muda", () => {
  const t = { path: "tests/unit.test.ts", added: 10, removed: 0 };
  assert.equal(classifyFix([{ path: "src/lib/scheduled.ts", added: 6, removed: 2 }, t]).level, 1);
  assert.equal(classifyFix([{ path: "src/lib/scheduled.ts", added: 6, removed: 2 }]).level, 2); // sem teste novo
  assert.equal(classifyFix([{ path: "src/lib/asaas.ts", added: 1, removed: 1 }, t]).level, 3); // pagamentos
  assert.equal(classifyFix([{ path: "src/lib/auth.ts", added: 1, removed: 1 }, t]).level, 3); // autenticação
  assert.equal(classifyFix([{ path: "src/lib/ops/monitor.ts", added: 1, removed: 1 }, t]).level, 3); // a própria segurança
  assert.equal(classifyFix([{ path: ".github/workflows/ci.yml", added: 1, removed: 1 }, t]).level, 3);
  assert.equal(classifyFix([{ path: "package.json", added: 1, removed: 0 }, t]).level, 3);
  assert.equal(classifyFix([{ path: "supabase/migrations/2027_x.sql", added: 3, removed: 0, patch: "+alter table public.leads add column x text;" }, t]).level, 2);
  assert.equal(classifyFix([{ path: "supabase/migrations/2027_x.sql", added: 3, removed: 0, patch: "+drop table public.leads;" }, t]).level, 3);
  assert.equal(classifyFix([{ path: "supabase/migrations/2027_x.sql", added: 3, removed: 0, patch: "+delete from public.messages where 1=1;" }, t]).level, 3);
  assert.equal(classifyFix([{ path: "src/lib/x.ts", added: 150, removed: 100 }, t]).level, 2); // grande demais
  assert.equal(classifyFix([{ path: "src/lib/x.ts", added: 5, removed: 0 }, { path: "tests/unit.test.ts", added: 0, removed: 8 }]).level, 2); // apagou teste
  assert.equal(classifyFix([]).level, 3);
  assert.equal(maxLevel(1, 3), 3);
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
import { generateKeyPairSync, sign as signRsa } from "node:crypto";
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
