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
import os
import sys
_SEM_BYTECODE = "/dev/null/sem-bytecode"
if __name__ == "__main__" and not (sys.flags.isolated and sys.flags.dont_write_bytecode and sys.pycache_prefix == _SEM_BYTECODE):
    os.execv(sys.executable, [sys.executable, "-I", "-B", "-X", "pycache_prefix=" + _SEM_BYTECODE, os.path.abspath(__file__), *sys.argv[1:]])
sys.dont_write_bytecode = True
sys.pycache_prefix = _SEM_BYTECODE
import io
import os
import subprocess
import re
import sys
import tokenize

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
          "python3 .github/ops/executar_testes.py isolado" in run_de(istep) and "--confiavel-sha ${{ github.sha }} --origem agente --conferir-main origin" in run_de(istep) and "sudo" in run_de(istep))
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
    check("ci: o job se chama 'testes' (check obrigatório da main)", list(c["jobs"]) == ["testes"] and "name" not in c["jobs"]["testes"])
    check("ci: só leitura", c.get("permissions") == {"contents": "read"})
    check("ci: pode ser disparada nas branches do agente", "workflow_dispatch" in (c.get("on") or c.get(True)))
    check("ci: checkout sem credencial salva", checkout_ok(c["jobs"]["testes"]))
    ct = c["jobs"]["testes"]
    cn = [s.get("name") or s.get("run") or s.get("uses") for s in ct["steps"]]
    # Auditoria 2 do PR #7: a origem confiável é um commit da main (SHA), nunca um ref nem a própria branch
    org = next((s for s in ct["steps"] if s.get("id") == "origem"), {"run": ""})
    check("ci: checkout com histórico (o commit confiável precisa estar no repositório)", (ct["steps"][0].get("with") or {}).get("fetch-depth") == 0)
    check("ci: origem confiável por SHA conforme o evento (pull_request = 1º pai do merge; push = o commit; dispatch = main atual)",
          "pull_request) SHA=$(git rev-parse HEAD^1)" in run_de(org) and "push) SHA=$(git rev-parse HEAD)" in run_de(org) and "git fetch -q --no-tags origin main" in run_de(org))
    check("ci: a main remota precisa ser a referência (main atualizada durante a validação reprova)",
          "git ls-remote origin refs/heads/main" in run_de(org) and '[ "$REMOTA" = "$SHA" ] ||' in run_de(org) and "--conferir-main origin" in run_de(org))
    check("ci: branch do agente precisa partir da main de referência", 'git merge-base --is-ancestor "$SHA" HEAD' in run_de(org))
    check("ci: nenhum checkout por nome de branch para a área de confiança", not any((s.get("with") or {}).get("path") == ".confiavel" for s in ct["steps"]))
    g = next((s for s in ct["steps"] if s.get("id") == "guardioes"), {"run": ""})
    check("ci: área de confiança extraída do SHA e conferida blob a blob", 'git archive "$SHA" tests/seguranca .github' in run_de(g)
          and 'git ls-tree -r "$SHA" -- tests/seguranca .github' in run_de(g) and "git hash-object" in run_de(g) and '[ "$ESPERADO" = "$OBTIDO" ] ||' in run_de(g))
    check("ci: branch do agente que mexe na área de confiança é reprovada", '= agente ] && AGENTE=true' in run_de(g) and '[ "$MUDOU" = true ] && [ "$AGENTE" = true ]' in run_de(g) and "exit 1" in run_de(g))
    check("ci: guardiões da main substituem os da branch", "cp -a .confiavel/tests/seguranca tests/seguranca" in run_de(g))
    check("ci: guardiões rodam antes dos testes que executam código", "Testes guardiões (versão da main)" in cn and cn.index("Guardiões vêm da main (o código testado não consegue trocá-los)") < cn.index("Testes guardiões (versão da main)") < cn.index("Testes isolados (camadas A, B e C)"))
    check("ci: guardiões rodam depois de tipos e lint (a área de confiança não entra no typecheck)", cn.index("npm run lint") < cn.index("Guardiões vêm da main (o código testado não consegue trocá-los)"))
    gr = run_de(next(s for s in ct["steps"] if s.get("name") == "Testes guardiões (versão da main)"))
    check("ci: guardiões incluem política, validador, workflows, publicação e migração da Central", all(x in gr for x in ("politica_test.py", "validate_patch_test.py", "workflow_policy_test.py", "publicar_test.py", "migration_ops_test.mjs")))
    steps_ct = {s.get("name"): s for s in ct["steps"]}
    check("ci: guardiões da main pelo executor confiável", "python3 .github/ops/executar_testes.py guardioes" in gr)
    check("ci: guardiões da main só viram informação em PR de pessoa que muda a área de confiança",
          str(steps_ct["Testes guardiões (versão da main)"].get("continue-on-error")) == "${{ steps.guardioes.outputs.proprios == 'sim' }}")
    br = steps_ct.get("Testes guardiões da própria branch (PR de pessoa que muda a segurança)", {})
    check("ci: guardiões da branch são obrigatórios", "continue-on-error" not in br and "executar_testes.py guardioes" in run_de(br))
    iso = steps_ct.get("Testes isolados (camadas A, B e C)", {"run": ""})
    check("ci: testes que executam código da branch só pela área isolada (obrigatória)",
          "executar_testes.py isolado" in run_de(iso) and "sudo" in run_de(iso) and "continue-on-error" not in iso)
    # Auditoria 5 do PR #7: o bloqueio de integridade da 5b (código 3) nunca vira verde sem liberação explícita do dono
    check("ci: o job só lê (contents) e lê comentários do PR (pull-requests), nada mais", ct.get("permissions") == {"contents": "read", "pull-requests": "read"})
    cmd_exec = [l for l in run_de(iso).splitlines() if "executar_testes.py isolado" in l]
    check("ci: o token de leitura não chega ao executor (o comando que roda o executor começa por sudo -E env -u LIBERACAO_TOKEN)",
          len(cmd_exec) == 1 and re.match(r"\s*sudo -E env -u LIBERACAO_TOKEN ", cmd_exec[0]) is not None and cmd_exec[0].count("LIBERACAO_TOKEN") == 1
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
    r = subprocess.run(["python3", ".github/ops/executar_testes.py", "isolado", "/tmp/x-wf.json", "--confiavel-dir", "."], cwd=ROOT,
                       capture_output=True, text=True, env={**os.environ, "GITHUB_ACTIONS": "true"})
    check("executor: --confiavel-dir é recusado na CI", r.returncode != 0 and "não vale na CI" in (r.stderr + r.stdout))
    check("ci: nenhum teste roda pelo package.json nem fora do executor",
          not any(re.search(r"npm (run )?test|\btsx\b|node --test", s.get("run", "")) for s in ct["steps"]))
    check("publicar.py: confere os arquivos do PR com a política da main", "politica.zona(pol, f)" in pubpy and "import politica" in pubpy)
    check("publicar.py: recusa PR que remove, renomeia ou copia arquivo", 'f.get("status") not in ("added", "modified")' in pubpy and "previous_filename" in pubpy)
    co_path = os.path.join(ROOT, ".github", "CODEOWNERS")
    co_txt = open(co_path, encoding="utf-8").read() if os.path.exists(co_path) else ""
    check("CODEOWNERS: cobre a área de confiança e os arquivos sensíveis", all(f"\n{x} " in "\n" + co_txt for x in ("/.github/", "/tests/seguranca/", "/src/lib/ops/", "/src/proxy.ts", "/src/lib/supabase/", "/package.json")))
    politica_auditoria9()
    if not os.environ.get("NEXO_SEM_AUTOTESTE_POLITICA"):
        autoteste_sem_comentarios()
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
    ci = load("ci.yml")["jobs"]["testes"]
    iso = next(s for s in ci["steps"] if s.get("name") == "Testes isolados (camadas A, B e C)")
    r = run_de(iso)
    check("A9-04: o executor da CI recebe a identidade esperada (PR: --esperado-pr com o head do PR; push e dispatch: --esperado-commit)",
          'ID="--esperado-pr $HEAD_SHA"' in r and 'ID="--esperado-commit $GITHUB_SHA"' in r and re.search(r"executar_testes\.py isolado .*\$ID", r.replace("\n", " ")) is not None
          and iso.get("env", {}).get("HEAD_SHA") == "${{ github.event.pull_request.head.sha }}")
    pg = run_de(next(s for s in ci["steps"] if "PostgreSQL 17.11" in s.get("name", "")))
    check("A9-06/A10-06: o teste de migrations no PostgreSQL real usa a instância privada (iniciar.sh/parar.sh) e espera o papel comum",
          'eval "$(bash .github/ops/pg17/iniciar.sh /tmp/pg17/node_modules)"' in pg and 'parar.sh "$PGTESTE_DIR"' in pg
          and "MIG_PG_ESPERA_SEM_SUPERUSUARIO=1" in pg and "postgres://postgres@" not in pg)
    check("A10-06: nenhum PostgreSQL da CI com trust, socket em /tmp ou superusuário por TCP",
          "trust" not in pg and "-k /tmp" not in pg and "initdb" not in pg)
    ini = open(os.path.join(ROOT, ".github", "ops", "pg17", "iniciar.sh"), encoding="utf-8").read()
    ini_codigo = codigo_shell(ini)
    check("A10-06: iniciar.sh — pasta privada (mktemp, 0700), socket 0700, peer para o superusuário, scram para migracao, sem trust",
          "mktemp -d" in ini_codigo and "chmod 700" in ini_codigo and "unix_socket_permissions=0700" in ini_codigo and "--auth-host=reject" in ini_codigo
          and '"local all $SU peer"' in ini_codigo and '"host all migracao 127.0.0.1/32 scram-sha-256"' in ini_codigo and "trust" not in ini_codigo)
    gs = [run_de(s) for f in ("ci.yml", "ops-autofix.yml") for job in load(f)["jobs"].values() for s in job.get("steps", []) if "requisitos-ci.txt" in run_de(s)]
    check("A10-09: o PyYAML fixado é sempre baixado pelo hash (pip download --require-hashes --no-deps), nunca instalado só se faltar",
          bool(gs) and all("pip download" in g and "--require-hashes" in g and "--no-deps" in g and "import yaml" not in g and "pip install" not in g for g in gs))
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
        alvo = 'sudo -E env -u LIBERACAO_TOKEN "PATH=$PATH"'
        adulterado = t.replace(alvo, '# sudo -E env -u LIBERACAO_TOKEN\n          sudo -E "PATH=$PATH"', 1)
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
    sys.exit(1 if run_all() else 0)
