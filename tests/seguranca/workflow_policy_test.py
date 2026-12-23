#!/usr/bin/env python3
"""Política de segurança dos workflows da Central de Autonomia (teste estático).

Lê os YAML reais e falha se alguém (pessoa ou IA) afrouxar a separação de privilégios:
quem tem credencial, quem executa código, de onde vem o patch e como o merge acontece.
Uso: python3 tests/seguranca/workflow_policy_test.py   (também roda pelo pytest)
"""
import os
import subprocess
import re
import sys

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WF = os.path.join(ROOT, ".github", "workflows")
OPS = os.path.join(ROOT, ".github", "ops")
EXEC = re.compile(r"\b(npm (ci|i|install|run|test|exec)|npx|node |tsx|yarn|pnpm)\b")
passed = failed = 0


def load(name):
    return yaml.safe_load(open(os.path.join(WF, name), encoding="utf-8"))


def text(x):
    return yaml.dump(x, allow_unicode=True)


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print("  ✓", name)
    else:
        failed += 1
        print("  ✗", name)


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
    return "\n".join(s.get("run", "") for s in job["steps"])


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
    tools_line = next(l for l in claude["run"].splitlines() if l.strip().startswith('TOOLS=('))
    check("investigar: IA sem nenhuma ferramenta de shell", "Bash" not in tools_line and "Bash(" not in claude["run"].split("--disallowedTools")[0].split("TOOLS=")[-1])
    check("investigar: Bash explicitamente proibido", '--disallowedTools "Bash"' in claude["run"])
    check("investigar: sem configurações do repositório nem MCP", "--setting-sources user" in claude["run"] and "--strict-mcp-config" in claude["run"])
    patch = next(s for s in inv["steps"] if str(s.get("name", "")).startswith("Gerar o patch"))
    check("investigar: patch gerado sem token no ambiente", "secrets" not in text(patch))
    check("investigar: .git original reposto antes de qualquer git", patch["run"].index("cp -a /tmp/git-original .git") < patch["run"].index("git -c core.fsmonitor=false add"))
    check("investigar: IA não edita testes guardiões nem a Central", all(x in claude["run"] for x in ('"Edit(./tests/seguranca/**)"', '"Write(./tests/seguranca/**)"', '"Edit(./src/lib/ops/**)"', '"Write(./src/lib/ops/**)"', '"Edit(./.github/**)"')))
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
    check("validar: guardiões e área de confiança repostos do commit da main", gstep is not None and "checkout ${{ github.sha }} -- tests/seguranca .github" in gstep["run"] and "git diff --quiet ${{ github.sha }} -- tests/seguranca .github" in gstep["run"])
    check("validar: guardiões rodam antes dos testes que executam código do patch", gstep is not None and vn.index("Testes guardiões da main") < vn.index(ISO) and vn.index("aplicar") < vn.index("Testes guardiões da main"))
    check("validar: guardiões incluem política, validador, workflows e publicação", gstep is not None and all(x in gstep["run"] for x in ("politica_test.py", "validate_patch_test.py", "workflow_policy_test.py", "publicar_test.py")))
    check("validar: sha e árvore vêm de passos anteriores aos testes", val["outputs"]["sha256"].startswith("${{ steps.patch.") and val["outputs"]["tree"].startswith("${{ steps.aplicar."))
    # PR #7 — integridade dos testes: área isolada do executor confiável é a única fonte do resultado
    istep = next((s for s in val["steps"] if s.get("name") == ISO), {"run": ""})
    check("validar: guardiões do host não executam código do patch (sem test:guardioes, sem npm)",
          "test:guardioes" not in (gstep or {}).get("run", "") and "npm" not in (gstep or {}).get("run", ""))
    check("validar: testes que executam código do patch só pela área isolada, com os testes da main como referência",
          "python3 .github/ops/executar_testes.py isolado" in istep["run"] and "--confiavel-sha ${{ github.sha }} --origem agente --conferir-main origin" in istep["run"] and "sudo" in istep["run"])
    depois = val["steps"][vn.index("aplicar"):]
    check("validar: depois de aplicar o patch, nenhum teste roda fora do executor (npm test, tsx, node --test)",
          not any(re.search(r"npm (run )?test|\btsx\b|node --test", s.get("run", "")) for s in depois))
    check("validar: um único passo decide os testes que executam código do patch",
          sum(1 for s in depois if "executar_testes.py isolado" in s.get("run", "")) == 1 and not any(s.get("name") in ("Testes unitários", "Testes de banco") for s in depois))
    check("validar: o executor usado é o da main (reposto antes, no passo dos guardiões)", vn.index("Testes guardiões da main") < vn.index(ISO))

    pub = j["publicar"]
    check("publicar: permissões exatas", pub["permissions"] == {"contents": "write", "pull-requests": "write", "actions": "write", "id-token": "write"})
    check("publicar: checkout sem credencial salva", checkout_ok(pub))
    check("publicar: não executa nada (sem npm, npx, node)", not any(EXEC.search(s.get("run", "")) for s in pub["steps"]))
    check("publicar: não instala Node", not any(str(s.get("uses", "")).startswith("actions/setup-node") for s in pub["steps"]))
    check("publicar: token do GitHub só no passo do PR", steps_with(pub, "github.token") == ["Enviar a branch, abrir o PR e disparar a CI obrigatória"])
    ap = next(s for s in pub["steps"] if s.get("id") == "aplicar")["run"]
    check("publicar: confere o sha256 testado", '"$SHA" = "$TESTED_PATCH"' in ap)
    check("publicar: confere a árvore testada", '"$(git write-tree)" = "$TESTED_TREE"' in ap)
    check("publicar: só publica se validar passou", '[ "$VALIDAR" != "success" ]' in ap)
    check("publicar: commit sem hooks", "core.hooksPath=/dev/null" in ap and "--no-verify" in ap)
    pr = next(s for s in pub["steps"] if s.get("id") == "pr")["run"]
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
    portao = next(i for i, s in enumerate(rv["steps"]) if "gate.py reverter" in s.get("run", ""))
    check("rollback: portão da Central (2ª confirmação do dono) antes de reverter", portao < rnames.index("Reverter numa branch (sem hooks)"))
    check("rollback: commit a reverter vem do portão, não de entrada", "inputs.sha" not in text(r) and "merged_sha" in rv["steps"][portao]["run"])
    check("rollback: sem permissão no nível do workflow", r.get("permissions") == {})
    check("rollback: não executa código do repositório", not any(EXEC.search(s.get("run", "")) for s in rv["steps"]))
    check("rollback: nunca empurra para a main", not re.search(r"HEAD:main|refs/heads/main", rt))
    mstep = next(s for s in rv["steps"] if "gh pr merge" in s.get("run", ""))["run"]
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
    pubpy = open(os.path.join(OPS, "publicar.py"), encoding="utf-8").read()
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
          "pull_request) SHA=$(git rev-parse HEAD^1)" in org["run"] and "push) SHA=$(git rev-parse HEAD)" in org["run"] and "git fetch -q --no-tags origin main" in org["run"])
    check("ci: a main remota precisa ser a referência (main atualizada durante a validação reprova)",
          "git ls-remote origin refs/heads/main" in org["run"] and '[ "$REMOTA" = "$SHA" ] ||' in org["run"] and "--conferir-main origin" in org["run"])
    check("ci: branch do agente precisa partir da main de referência", 'git merge-base --is-ancestor "$SHA" HEAD' in org["run"])
    check("ci: nenhum checkout por nome de branch para a área de confiança", not any((s.get("with") or {}).get("path") == ".confiavel" for s in ct["steps"]))
    g = next((s for s in ct["steps"] if s.get("id") == "guardioes"), {"run": ""})
    check("ci: área de confiança extraída do SHA e conferida blob a blob", 'git archive "$SHA" tests/seguranca .github' in g["run"]
          and 'git ls-tree -r "$SHA" -- tests/seguranca .github' in g["run"] and "git hash-object" in g["run"] and '[ "$ESPERADO" = "$OBTIDO" ] ||' in g["run"])
    check("ci: branch do agente que mexe na área de confiança é reprovada", '= agente ] && AGENTE=true' in g["run"] and '[ "$MUDOU" = true ] && [ "$AGENTE" = true ]' in g["run"] and "exit 1" in g["run"])
    check("ci: guardiões da main substituem os da branch", "cp -a .confiavel/tests/seguranca tests/seguranca" in g["run"])
    check("ci: guardiões rodam antes dos testes que executam código", "Testes guardiões (versão da main)" in cn and cn.index("Guardiões vêm da main (o código testado não consegue trocá-los)") < cn.index("Testes guardiões (versão da main)") < cn.index("Testes isolados (camadas A, B e C)"))
    check("ci: guardiões rodam depois de tipos e lint (a área de confiança não entra no typecheck)", cn.index("npm run lint") < cn.index("Guardiões vêm da main (o código testado não consegue trocá-los)"))
    gr = next(s for s in ct["steps"] if s.get("name") == "Testes guardiões (versão da main)")["run"]
    check("ci: guardiões incluem política, validador, workflows, publicação e migração da Central", all(x in gr for x in ("politica_test.py", "validate_patch_test.py", "workflow_policy_test.py", "publicar_test.py", "migration_ops_test.mjs")))
    steps_ct = {s.get("name"): s for s in ct["steps"]}
    check("ci: guardiões da main pelo executor confiável", "python3 .github/ops/executar_testes.py guardioes" in gr)
    check("ci: guardiões da main só viram informação em PR de pessoa que muda a área de confiança",
          str(steps_ct["Testes guardiões (versão da main)"].get("continue-on-error")) == "${{ steps.guardioes.outputs.proprios == 'sim' }}")
    br = steps_ct.get("Testes guardiões da própria branch (PR de pessoa que muda a segurança)", {})
    check("ci: guardiões da branch são obrigatórios", "continue-on-error" not in br and "executar_testes.py guardioes" in br.get("run", ""))
    iso = steps_ct.get("Testes isolados (camadas A, B e C)", {"run": ""})
    check("ci: testes que executam código da branch só pela área isolada (obrigatória)",
          "executar_testes.py isolado" in iso["run"] and "sudo" in iso["run"] and "continue-on-error" not in iso)
    # Auditoria 5 do PR #7: o bloqueio de integridade da 5b (código 3) nunca vira verde sem liberação explícita do dono
    check("ci: o job só lê (contents) e lê comentários do PR (pull-requests), nada mais", ct.get("permissions") == {"contents": "read", "pull-requests": "read"})
    check("ci: o token de leitura não chega ao executor", "sudo -E env -u LIBERACAO_TOKEN" in iso["run"] and iso.get("env", {}).get("LIBERACAO_TOKEN") == "${{ github.token }}")
    check("ci: código 3 (bloqueado) só passa pela liberação explícita, e só em PR de pessoa",
          'if [ "$rc" = 3 ]; then' in iso["run"] and '[ "$GITHUB_EVENT_NAME" != pull_request ] || [ "$ORIGEM" != pessoa ]' in iso["run"]
          and "liberar_integridade.py /tmp/camada-isolada.json" in iso["run"] and iso["run"].rstrip().endswith('exit "$rc"'))
    check("ci: a liberação usa o commit do PR e o SHA confiável", iso.get("env", {}).get("HEAD_SHA") == "${{ github.event.pull_request.head.sha }}" and 'SHA_CONFIAVEL="$SHA"' in iso["run"])
    lib = open(os.path.join(ROOT, ".github", "ops", "liberar_integridade.py"), encoding="utf-8").read()
    check("liberar_integridade.py: donos vêm do CODEOWNERS do commit confiável e o comando é casado por inteiro",
          '"show", f"{confiavel}:.github/CODEOWNERS"' in lib and "COMANDO.fullmatch(" in lib and 'c["created_at"] == c["updated_at"]' in lib
          and "contexto_da_execucao(raiz, head, confiavel)" in lib and "conferir_contexto(" in lib)
    check("ci: a referência da camada A é o SHA da main para agentes e pessoas (nunca a própria branch)",
          '--confiavel-sha "$SHA"' in iso["run"] and '--origem "$ORIGEM"' in iso["run"] and "--confiavel-dir" not in iso["run"]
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
    print(f"\n{passed} passaram, {failed} falharam")
    return failed


def test_politica_dos_workflows():
    assert run_all() == 0


if __name__ == "__main__":
    sys.exit(1 if run_all() else 0)
