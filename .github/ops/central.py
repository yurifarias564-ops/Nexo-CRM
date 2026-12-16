#!/usr/bin/env python3
"""Conversa com a Central de Autonomia, autenticada por OIDC do GitHub.

O endereço da Central é FIXO aqui (não vem de entrada do workflow nem do evento): quem dispara
o workflow não consegue redirecionar o token OIDC para outro servidor. Arquivos em .github/
não podem ser alterados pela IA (validate_patch.py recusa) e a main é protegida.
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

CENTRAL_URL = "https://nexo-crm-jet.vercel.app"
AUDIENCE = "nexo-ops"


def oidc_token():
    url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
    req_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not url or not req_token:
        raise SystemExit("Sem permissão id-token neste job: pedido recusado")
    sep = "&" if "?" in url else "?"
    req = urllib.request.Request(url + sep + "audience=" + urllib.parse.quote(AUDIENCE), headers={"Authorization": "Bearer " + req_token})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)["value"]


def post(path, body, timeout=60):
    """POST na Central. Devolve (status, json). Erros HTTP viram (status, corpo) sem exceção."""
    req = urllib.request.Request(
        CENTRAL_URL + path, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + oidc_token()},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}
