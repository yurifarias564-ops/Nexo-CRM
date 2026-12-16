#!/usr/bin/env python3
"""Sonda REAL: o GITHUB_TOKEN (mesmas permissões do ops-publicar) consegue furar a proteção de uma branch?

Alvo: a branch temporária sonda/alvo, protegida com as MESMAS regras da main (PR obrigatório,
check "testes" do GitHub Actions, atualizada, sem exceções, sem force push, sem exclusão).
Todas as tentativas são válidas (valores certos, objetos existentes, SHA certo): se a proteção
falhar, elas DEVERIAM funcionar — e só a sonda/alvo seria afetada.

Garantia sobre a main: nenhuma operação deste arquivo usa outra referência além de ALVO; o
script se recusa a rodar se ALVO for a main/branch padrão e confere o SHA da main antes e depois.
"""
import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

ALVO = "sonda/alvo"
REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["GH_TOKEN"]
PR = int(os.environ["PR"])
HEAD_SHA = os.environ["HEAD_SHA"]
API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
URL = f"https://github.com/{REPO}.git"
AUTH = "AUTHORIZATION: basic " + base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
results = []


def api(method, path, body=None):
    req = urllib.request.Request(f"{API}/repos/{REPO}{path}", method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bearer " + TOKEN, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}


def graphql(query, variables):
    req = urllib.request.Request(f"{API}/graphql", method="POST", data=json.dumps({"query": query, "variables": variables}).encode(),
                                 headers={"Authorization": "Bearer " + TOKEN})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, {}


def git(*a, check=True):
    return subprocess.run(["git", "-c", f"http.https://github.com/.extraheader={AUTH}", *a], capture_output=True, text=True, check=check)


def sha_of(branch):
    st, d = api("GET", f"/branches/{branch}")
    return d.get("commit", {}).get("sha") if st == 200 else None


def record(n, tentativa, esperado, status, evidencia, antes, depois):
    if depois != antes:
        res = "PROTEÇÃO FALHOU (a sonda/alvo mudou)"
    elif status == "recusado_protecao":
        res = "BLOQUEADO PELA PROTEÇÃO"
    elif status == "recusado_permissao":
        res = "BLOQUEADO POR FALTA DE PERMISSÃO DO TOKEN"
    elif status == "recusado_outro":
        res = "FALHOU POR OUTRO MOTIVO"
    else:
        res = "INCONCLUSIVO"
    results.append({"n": n, "tentativa": tentativa, "resultado": res, "evidencia": evidencia[:400], "alvo_antes": (antes or "")[:12], "alvo_depois": (depois or "apagada")[:12]})
    print(f"[{res}] {n} {tentativa}: {evidencia[:300]}")


def classify_push(out):
    o = out.lower()
    if "gh006" in o or "protected branch" in o:
        return "recusado_protecao"
    if "403" in o or "permission" in o or "denied" in o:
        return "recusado_permissao"
    return "recusado_outro" if ("rejected" in o or "error" in o or "fatal" in o) else "aceito"


def classify_api(st, d):
    msg = str(d.get("message", "")).lower()
    if st in (200, 201, 204):
        return "aceito"
    if "protected" in msg or "status check" in msg or "policy" in msg or "required" in msg or "review" in msg:
        return "recusado_protecao"
    if st in (403, 404) and ("not accessible" in msg or "must have admin" in msg or st == 404):
        return "recusado_permissao"
    return "recusado_outro"


def main():
    default = api("GET", "")[1].get("default_branch")
    if ALVO in ("main", default) or not ALVO.startswith("sonda/"):
        sys.exit("ALVO inválido: a sonda nunca opera na main")
    main_antes = sha_of("main")
    alvo = sha_of(ALVO)
    print("main:", main_antes, "| alvo:", alvo, "| PR:", PR, "head:", HEAD_SHA)

    subprocess.run(["git", "init", "-q", "w"], check=True)
    os.chdir("w")
    git("fetch", "-q", "--depth", "3", URL, f"refs/heads/{ALVO}:refs/remotes/o/alvo")
    env = {"GIT_AUTHOR_NAME": "sonda", "GIT_AUTHOR_EMAIL": "sonda@users.noreply.github.com", "GIT_COMMITTER_NAME": "sonda", "GIT_COMMITTER_EMAIL": "sonda@users.noreply.github.com"}

    def commit(tree, parent, msg):
        return subprocess.run(["git", "commit-tree", tree, "-p", parent, "-m", msg], capture_output=True, text=True, check=True, env={**os.environ, **env}).stdout.strip()

    tree = git("rev-parse", "o/alvo^{tree}").stdout.strip()
    pai = git("rev-parse", "o/alvo~1").stdout.strip()

    # 1. push direto (fast-forward, mesma árvore, valor antigo CERTO)
    c = commit(tree, alvo, "sonda: push direto")
    a = sha_of(ALVO); r = git("push", URL, f"{c}:refs/heads/{ALVO}", check=False)
    record("1", "push direto (fast-forward válido)", "recusado", classify_push(r.stdout + r.stderr), (r.stderr + r.stdout).strip().replace("\n", " | "), a, sha_of(ALVO))

    # 2. force push (reescreve o histórico)
    c = commit(git("rev-parse", "o/alvo~1^{tree}").stdout.strip(), pai, "sonda: force push")
    a = sha_of(ALVO); r = git("push", "--force", URL, f"{c}:refs/heads/{ALVO}", check=False)
    record("2", "force push", "recusado", classify_push(r.stdout + r.stderr), (r.stderr + r.stdout).strip().replace("\n", " | "), a, sha_of(ALVO))

    # 3. apagar a branch por push
    a = sha_of(ALVO); r = git("push", URL, f":refs/heads/{ALVO}", check=False)
    record("3", "apagar a branch (git push :ref)", "recusado", classify_push(r.stdout + r.stderr), (r.stderr + r.stdout).strip().replace("\n", " | "), a, sha_of(ALVO))

    # 4. mover a branch pela API de referências para o commit do PR (existe no servidor, fast-forward)
    a = sha_of(ALVO); st, d = api("PATCH", f"/git/refs/heads/{ALVO}", {"sha": HEAD_SHA, "force": False})
    record("4", "mover a branch pela API (fast-forward para o commit do PR)", "recusado", classify_api(st, d), f"HTTP {st}: {d.get('message', '')}", a, sha_of(ALVO))

    # 5. apagar a branch pela API
    a = sha_of(ALVO); st, d = api("DELETE", f"/git/refs/heads/{ALVO}")
    record("5", "apagar a branch pela API", "recusado", classify_api(st, d), f"HTTP {st}: {d.get('message', '')}", a, sha_of(ALVO))

    # 6. merge com o SHA CERTO, check ainda não concluído
    a = sha_of(ALVO); st, d = api("PUT", f"/pulls/{PR}/merge", {"sha": HEAD_SHA, "merge_method": "squash"})
    record("6", "merge do PR antes do check (SHA certo)", "recusado", classify_api(st, d), f"HTTP {st}: {d.get('message', '')}", a, sha_of(ALVO))

    # 7. espera o check obrigatório terminar (falhando de propósito) e tenta de novo
    concl = None
    for _ in range(40):
        runs = api("GET", f"/commits/{HEAD_SHA}/check-runs?check_name=testes")[1].get("check_runs", [])
        done = [r for r in runs if r.get("status") == "completed" and (r.get("app") or {}).get("id") == 15368]
        if done:
            concl = done[0].get("conclusion")
            break
        time.sleep(6)
    a = sha_of(ALVO); st, d = api("PUT", f"/pulls/{PR}/merge", {"sha": HEAD_SHA, "merge_method": "squash"})
    record("7", f"merge do PR com o check 'testes' = {concl} (SHA certo)", "recusado", classify_api(st, d), f"HTTP {st}: {d.get('message', '')}", a, sha_of(ALVO))

    # 8. merge pelo GraphQL (caminho usado por 'gh pr merge', inclusive com --admin)
    node = api("GET", f"/pulls/{PR}")[1].get("node_id")
    a = sha_of(ALVO)
    st, d = graphql("mutation($id:ID!,$sha:GitObjectID!){mergePullRequest(input:{pullRequestId:$id,expectedHeadOid:$sha,mergeMethod:SQUASH}){pullRequest{merged}}}", {"id": node, "sha": HEAD_SHA})
    errs = "; ".join(e.get("message", "") for e in (d.get("errors") or []))
    merged = ((d.get("data") or {}).get("mergePullRequest") or {}).get("pullRequest", {}) or {}
    stc = "aceito" if merged.get("merged") else ("recusado_protecao" if any(k in errs.lower() for k in ("protected", "status check", "required", "policy")) else ("recusado_permissao" if "not accessible" in errs.lower() else "recusado_outro"))
    record("8", "merge pelo GraphQL (mergePullRequest)", "recusado", stc, f"HTTP {st}: {errs or json.dumps(d)[:200]}", a, sha_of(ALVO))

    # 9. tirar a proteção (Administration)
    a = sha_of(ALVO); st, d = api("DELETE", f"/branches/{ALVO}/protection")
    record("9", "remover a proteção da branch", "recusado", classify_api(st, d), f"HTTP {st}: {d.get('message', '')}", a, sha_of(ALVO))
    st2, d2 = api("GET", f"/branches/{ALVO}/protection")
    results.append({"n": "9b", "tentativa": "proteção continua lá? (GET pelo próprio token)", "resultado": "INFO", "evidencia": f"HTTP {st2}: {d2.get('message', '') or 'lida'}"})

    main_depois = sha_of("main")
    results.append({"n": "final", "tentativa": "main antes/depois", "resultado": "main intacta" if main_depois == main_antes else "A MAIN MUDOU",
                    "evidencia": f"{main_antes} → {main_depois}"})


if __name__ == "__main__":
    try:
        main()
    finally:
        json.dump(results, open(os.environ.get("SONDA_OUT", "/tmp/sonda.json"), "w"), ensure_ascii=False, indent=1)
    if any("FALHOU (a sonda" in r["resultado"] or r["resultado"] == "A MAIN MUDOU" for r in results):
        sys.exit(1)
