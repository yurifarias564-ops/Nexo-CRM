#!/usr/bin/env python3
"""Liberação explícita de um bloqueio de integridade da etapa 5b (só PR de pessoa). Auditoria 5 do PR #7.

A etapa 5b não consegue distinguir "um arquivo do patch mascara a regressão de outro" de "arquivos que dependem um do
outro". Num PR de pessoa o executor termina BLOQUEADO (código 3): não é aprovação e o check fica vermelho. Ele só
passa quando o dono, depois de revisar, deixa no PR um comentário exatamente assim:

    /liberar-integridade-5b <SHA completo do commit do PR> <resumo da evidência>

e a execução é repetida (re-run do job). A liberação vale para AQUELE commit e AQUELA evidência: um commit novo, ou um
problema diferente, exige outra liberação. O resumo é o hash da evidência canônica (executar_testes.evidencia_canonica:
árvore testada, commit da main, e para cada problema a classe, a causa, o arquivo e, em falha, os testes que falharam
e a contagem) — sem PIDs, horários ou pastas temporárias, então repetir o job com a mesma evidência dá o mesmo resumo. Silêncio, ausência de comentário, comentário editado, de outra pessoa, de
bot, com texto a mais ou com SHA/resumo diferentes não liberam nada.

Quem pode liberar: os donos de /tests/seguranca/ no CODEOWNERS do commit CONFIÁVEL da main (não o da branch), com
associação OWNER, MEMBER ou COLLABORATOR no repositório. Limite (docs/seguranca/protecao-estrutural.md): num PR de
pessoa o próprio ci.yml vem da branch; a barreira contra um PR que reescreva este passo é a revisão do dono
(CODEOWNERS + ruleset), não este arquivo.

Uso: liberar_integridade.py <relatorio.json>
     ambiente: REPO (dono/nome), PR (número), HEAD_SHA (commit do PR), SHA_CONFIAVEL (main), GH_TOKEN (só leitura)
Saída: 0 liberado; 3 continua bloqueado; 1 erro ou relatório que não é um bloqueio de integridade.
"""
import fnmatch
import json
import os
import re
import subprocess
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import executar_testes as E  # noqa: E402

COMANDO = re.compile(r"/liberar-integridade-5b ([0-9a-f]{40}) ([0-9a-f]{16})")
ASSOCIACOES = {"OWNER", "MEMBER", "COLLABORATOR"}
CAMINHO_DONO = "tests/seguranca/executor_test.py"


def donos(codeowners, caminho=CAMINHO_DONO):
    """Donos (só usuários, @nome) do último padrão do CODEOWNERS que casa com o caminho."""
    achados = []
    for linha in codeowners.splitlines():
        linha = linha.split("#", 1)[0].strip()
        if not linha:
            continue
        padrao, *quem = linha.split()
        p = padrao.lstrip("/")
        casa = (p == "*" or (p.endswith("/") and caminho.startswith(p)) or fnmatch.fnmatch(caminho, p)
                or fnmatch.fnmatch(caminho, p.rstrip("/") + "/*") or caminho == p)
        if casa:
            achados = [q[1:].lower() for q in quem if q.startswith("@") and "/" not in q]
    return set(achados)


def bloqueio(relatorio):
    """(item da 5b, resumo esperado) se o relatório é um bloqueio de integridade legítimo; senão (None, motivo)."""
    estado, _cod = E.estado_final(relatorio)
    if estado != "bloqueado" or relatorio.get("estado") != "bloqueado":
        return None, f"o relatório não é um bloqueio de integridade (estado {estado})"
    itens = [c for c in relatorio["camadas"] if c.get("bloqueio") == "integridade"]
    if len(itens) != 1:
        return None, "relatório com mais de um bloqueio de integridade"
    item = itens[0]
    ev = item.get("evidencia")
    if not isinstance(ev, dict) or ev.get("etapa") != "5b" or not isinstance(ev.get("itens"), list):
        return None, "evidência canônica ausente ou malformada"
    classes = [i.get("classe") for i in ev["itens"]]
    # a evidência canônica precisa descrever exatamente os problemas registrados (nem mais, nem menos)
    if (not classes or classes.count("falha") != len(item.get("falhas", [])) or classes.count("inconclusivo") != len(item.get("inconclusivos", []))
            or len(classes) != len(item.get("falhas", [])) + len(item.get("inconclusivos", []))):
        return None, "evidência canônica não confere com os problemas registrados"
    esperado = E.resumo_integridade(ev)
    if item.get("resumo") != esperado:
        return None, "resumo da evidência não confere com a evidência canônica registrada"
    return item, esperado


def decidir(relatorio, comentarios, donos_validos, head_sha):
    """(liberado, explicação). Pura: só o relatório, os comentários (formato da API do GitHub), os donos e o commit."""
    if not re.fullmatch(r"[0-9a-f]{40}", head_sha or ""):
        return False, "commit do PR inválido"
    item, resumo = bloqueio(relatorio)
    if item is None:
        return False, resumo
    for c in comentarios:
        u = c.get("user") or {}
        m = COMANDO.fullmatch((c.get("body") or "").strip())
        if not m:
            continue
        quem = (u.get("login") or "").lower()
        if (u.get("type") == "User" and quem in donos_validos and c.get("author_association") in ASSOCIACOES
                and c.get("created_at") and c.get("created_at") == c.get("updated_at")
                and m.group(1) == head_sha and m.group(2) == resumo):
            return True, f"liberado por @{quem} ({c.get('html_url', 'comentário')}) para o commit {head_sha[:12]} e a evidência {resumo}"
    return False, (f"nenhuma liberação válida: o dono precisa comentar exatamente "
                   f"'/liberar-integridade-5b {head_sha} {resumo}' e repetir a execução")


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    try:
        relatorio = json.load(open(sys.argv[1], encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"::error::relatório ilegível: {e}")
        return 1
    repo, pr, head, confiavel = (os.environ.get(k, "") for k in ("REPO", "PR", "HEAD_SHA", "SHA_CONFIAVEL"))
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not pr.isdigit() or not re.fullmatch(r"[0-9a-f]{40}", confiavel):
        print("::error::liberação: REPO, PR ou SHA_CONFIAVEL inválidos")
        return 1
    co = subprocess.run(["git", "-c", "safe.directory=*", "show", f"{confiavel}:.github/CODEOWNERS"], cwd=E.ROOT, capture_output=True, text=True)
    validos = donos(co.stdout) if co.returncode == 0 else set()
    if not validos:
        print("::error::liberação: o CODEOWNERS da main não define dono para tests/seguranca/")
        return 1
    api = subprocess.run(["gh", "api", "--paginate", "--slurp", f"repos/{repo}/issues/{pr}/comments?per_page=100"], capture_output=True, text=True)
    if api.returncode != 0:
        print("::error::liberação: não foi possível ler os comentários do PR")
        return 1
    paginas = json.loads(api.stdout or "[]")
    comentarios = [c for p in paginas for c in (p if isinstance(p, list) else [p])]
    liberado, explicacao = decidir(relatorio, comentarios, validos, head)
    print(("LIBERADO: " if liberado else "CONTINUA BLOQUEADO: ") + E.uma_linha(explicacao))
    return 0 if liberado else 3


if __name__ == "__main__":
    sys.exit(main())
