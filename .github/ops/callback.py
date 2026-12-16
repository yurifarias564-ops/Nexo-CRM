#!/usr/bin/env python3
"""Envia o resultado do workflow para a Central (/api/ops/callback), autenticado por OIDC.

Uso: callback.py <started|finished|rolled_back|rollback_failed>

Autenticação: um token OIDC assinado pelo GitHub é pedido AQUI, no momento do envio, e só
funciona em jobs com `id-token: write` (inicio, publicar e o job do rollback — nenhum deles
executa código da IA). A Central confere assinatura, repositório, branch, evento e workflow.

O que é confiável vem deste job (status dos jobs, arquivos calculados do patch, SHA testado,
PR). O texto da IA (causa, plano...) e o consumo vêm do artefato do job "investigar" e são
tratados pela Central apenas como texto para exibir.
"""
import json
import os
import sys
import urllib.parse
import urllib.request


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def read_text(path, limit):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()[-limit:]
    except Exception:
        return None


def oidc_token():
    url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
    req_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not url or not req_token:
        raise SystemExit("Sem permissão id-token neste job: retorno recusado")
    sep = "&" if "?" in url else "?"
    req = urllib.request.Request(url + sep + "audience=" + urllib.parse.quote("nexo-ops"), headers={"Authorization": "Bearer " + req_token})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)["value"]


def finished_body():
    body = {"phase": "finished"}
    investigar = os.environ.get("INVESTIGAR")
    status = os.environ.get("STATUS") or ""
    res = read_json("/tmp/ia/result.json", {}) or {}
    body["result"] = {k: str(v)[:5000] for k, v in res.items() if k in (
        "root_cause", "plan", "fix_summary", "tests_run", "recurrence_risk", "prevention", "monitor_rule") and v}
    usage = read_json("/tmp/ia/usage.json", {}) or {}
    u = usage.get("usage") or {}
    body["usage"] = {
        "input_tokens": sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
        "output_tokens": int(u.get("output_tokens") or 0),
        "cost_usd": float(usage.get("total_cost_usd") or 0),
    }
    tests = read_text("/tmp/testes.txt", 15000)
    if tests:
        body["tests_output"] = tests

    if investigar != "success":
        body["phase"] = "failed"
        body["error"] = f"O job 'investigar' terminou como '{investigar}' (veja a execução)."
        return body
    if status == "recusado":
        body["tests_ok"] = False
        body["rejected"] = (read_text("/tmp/error.txt", 1000) or "patch recusado").strip()
        return body
    if status == "sem_alteracao":
        return body
    files = read_json("/tmp/files.json", []) or []
    body["files"] = files[:100]
    if status == "testes_falharam":
        body["tests_ok"] = False
        return body
    if status == "pronto" and os.environ.get("PR_OK") == "success":
        pr = read_json("/tmp/pr.json", {}) or {}
        body.update({
            "tests_ok": True, "tested_sha": os.environ["TESTED_SHA"], "branch": os.environ.get("BRANCH"),
            "pr_number": int(pr["number"]), "pr_url": pr["url"],
        })
        return body
    body["phase"] = "failed"
    body["error"] = (read_text("/tmp/error.txt", 1000) or f"Falha ao publicar o PR (status {status or 'vazio'}).").strip()
    return body


def main():
    phase = sys.argv[1]
    if phase == "finished":
        body = finished_body()
    elif phase in ("rolled_back", "rollback_failed"):
        body = {"phase": phase, "revert_sha": os.environ.get("REVERT_SHA") or None, "revert_pr_url": os.environ.get("REVERT_PR_URL") or None,
                "error": (read_text("/tmp/error.txt", 1500) or None) if phase == "rollback_failed" else None}
        body = {k: v for k, v in body.items() if v is not None}
    else:
        body = {"phase": phase}
    body["investigation_id"] = os.environ["INV_ID"]
    body["run_url"] = os.environ.get("RUN_URL")

    req = urllib.request.Request(
        os.environ["CALLBACK_URL"], data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + oidc_token()},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        print("retorno:", r.status, body["phase"])


if __name__ == "__main__":
    main()
