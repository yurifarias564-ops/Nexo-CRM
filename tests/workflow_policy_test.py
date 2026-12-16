#!/usr/bin/env python3
"""Política de segurança dos workflows da Central de Autonomia (teste estático).

Lê os YAML reais e falha se alguém (pessoa ou IA) afrouxar a separação de privilégios:
quem tem credencial, quem executa código, de onde vem o patch e como o merge acontece.
Uso: python3 tests/workflow_policy_test.py   (também roda pelo pytest)
"""
import os
import re
import sys

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WF = os.path.join(ROOT, ".github", "workflows")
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

    a = load("ops-autofix.yml")
    j = a["jobs"]
    check("autofix: sem permissão no nível do workflow", a.get("permissions") == {})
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
    names = [s.get("name") for s in inv["steps"]]
    check("investigar: .git guardado ANTES da IA", names.index("Guardar o .git original (a IA não pode influenciar os comandos git seguintes)") < names.index("Claude Code investiga (sem executar código)"))

    val = j["validar"]
    check("validar: só contents: read (executa o código do patch)", val["permissions"] == {"contents": "read"})
    check("validar: checkout sem credencial salva", checkout_ok(val))
    check("validar: nenhum segredo nem token", "secrets." not in text(val) and "github.token" not in text(val) and "id-token" not in text(val))
    vn = [s.get("id") or s.get("name") or s.get("uses") for s in val["steps"]]
    check("validar: valida o patch antes de instalar, aplicar e testar", vn.index("patch") < vn.index("aplicar") < vn.index("Testes unitários"))
    check("validar: tipos e lint antes dos testes que executam código", vn.index("Typecheck") < vn.index("Lint") < vn.index("Testes unitários") < vn.index("Testes de banco"))
    check("validar: sha e árvore vêm de passos anteriores aos testes", val["outputs"]["sha256"].startswith("${{ steps.patch.") and val["outputs"]["tree"].startswith("${{ steps.aplicar."))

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
    rt = text(rv)
    check("rollback: sem permissão no nível do workflow", r.get("permissions") == {})
    check("rollback: não executa código do repositório", not any(EXEC.search(s.get("run", "")) for s in rv["steps"]))
    check("rollback: nunca empurra para a main", not re.search(r"HEAD:main|refs/heads/main", rt))
    mstep = next(s for s in rv["steps"] if "gh pr merge" in s.get("run", ""))["run"]
    check("rollback: merge só depois da CI verde", mstep.index('"completed success"') < mstep.index("gh pr merge"))
    check("rollback: merge preso ao SHA da reversão", "--match-head-commit" in mstep)
    check("rollback: checkout sem credencial salva", checkout_ok(rv))

    c = load("ci.yml")
    check("ci: o job se chama 'testes' (check obrigatório da main)", list(c["jobs"]) == ["testes"] and "name" not in c["jobs"]["testes"])
    check("ci: só leitura", c.get("permissions") == {"contents": "read"})
    check("ci: pode ser disparada nas branches do agente", "workflow_dispatch" in (c.get("on") or c.get(True)))
    check("ci: checkout sem credencial salva", checkout_ok(c["jobs"]["testes"]))
    print(f"\n{passed} passaram, {failed} falharam")
    return failed


def test_politica_dos_workflows():
    assert run_all() == 0


if __name__ == "__main__":
    sys.exit(1 if run_all() else 0)
