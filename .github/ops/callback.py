#!/usr/bin/env python3
"""Envia o resultado do workflow para o Nexo CRM (/api/ops/callback).

Uso: callback.py <fase>   (started | finished | failed | rolled_back | rollback_failed)
Lê o que os passos anteriores deixaram em /tmp e nas variáveis de ambiente.
Os campos "testes passaram" e "arquivos alterados" vêm do próprio workflow, não da IA.
"""
import json
import os
import sys
import urllib.request


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def read_text(path, limit):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            data = f.read()
        return data[-limit:]
    except Exception:
        return None


def main():
    phase = sys.argv[1]
    body = {
        "investigation_id": os.environ["INV_ID"],
        "token": os.environ["CALLBACK_TOKEN"],
        "phase": phase,
        "run_url": os.environ.get("RUN_URL"),
    }
    if phase in ("finished", "failed"):
        res = read_json("/tmp/ops-result.json") or {}
        body["result"] = {k: str(v)[:5000] for k, v in res.items() if k in (
            "root_cause", "plan", "fix_summary", "tests_run", "recurrence_risk", "prevention", "monitor_rule") and v}
        files = read_json("/tmp/files.json") or []
        if files:
            body["files"] = files[:100]
        tests = read_text("/tmp/tests.txt", 15000)
        if tests:
            body["tests_output"] = tests
        if os.environ.get("TESTS_OK") in ("true", "false"):
            body["tests_ok"] = os.environ["TESTS_OK"] == "true"
        pr = read_json("/tmp/pr.json") or {}
        if pr.get("number"):
            body["pr_number"] = int(pr["number"])
            body["pr_url"] = pr.get("url")
        for env_key, key in (("BRANCH", "branch"), ("COMMIT_SHA", "commit_sha")):
            if os.environ.get(env_key):
                body[key] = os.environ[env_key]
        usage = read_json("/tmp/claude.json") or {}
        u = usage.get("usage") or {}
        tin = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        body["usage"] = {
            "input_tokens": tin,
            "output_tokens": int(u.get("output_tokens") or 0),
            "cost_usd": float(usage.get("total_cost_usd") or 0),
        }
    if phase in ("failed", "rollback_failed"):
        body["error"] = (os.environ.get("ERROR") or read_text("/tmp/error.txt", 3500) or "o workflow falhou")[:3900]
    if phase in ("rolled_back", "rollback_failed"):
        if os.environ.get("REVERT_SHA"):
            body["revert_sha"] = os.environ["REVERT_SHA"]
        if os.environ.get("TESTS_OK") in ("true", "false"):
            body["tests_ok"] = os.environ["TESTS_OK"] == "true"

    req = urllib.request.Request(
        os.environ["CALLBACK_URL"], data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        print("retorno:", r.status)


if __name__ == "__main__":
    main()
