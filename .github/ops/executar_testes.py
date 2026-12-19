#!/usr/bin/env python3
"""Executor confiável dos testes (camadas A, B e C). Roda sempre a versão da main.

Por que existe: o código de saída de um processo de testes não prova nada. Um teste novo com
process.exit(0) faz o node:test reportar o ARQUIVO inteiro como um único teste aprovado e sair
com 0, sem rodar o resto. Este executor não confia no código de saída nem em arquivo produzido
pelo próprio patch: ele mesmo chama o executor de testes (sem passar pelo package.json), lê o
relatório TAP gravado pelo processo pai do node:test numa pasta temporária criada aqui, e confere:

  - o resumo final existe (sem resumo = suíte interrompida);
  - nenhum teste falhou, foi cancelado, ignorado (skip) ou ficou pendente (todo);
  - nenhum arquivo foi reportado como "teste" (sinal de que terminou antes de reportar os testes);
  - quantidade executada >= quantidade declarada no código (contagem estática feita aqui);
  - na camada B, quantidade executada >= quantidade da main (testes existentes não somem);
  - na camada B, os arquivos de teste não usam o que nunca é legítimo num teste (encerrar o
    processo, pular, marcar como pendente, only, reporter, cache de módulos).

Camadas:
  A  guardioes  testes guardiões, vindos da main (o patch não alcança tests/seguranca nem .github);
                rodam ANTES de qualquer teste do patch, cada suíte em processo próprio.
  B  patch      testes do patch (tests/unit.test.ts e tests/correcoes/), em processo separado,
                ambiente limpo (sem variáveis do runner, sem credenciais).
  C  conferência independente do resultado de cada execução (acima), feita por este processo.

Uso:
  executar_testes.py guardioes <saida.json> <suite>...
  executar_testes.py patch     <saida.json> [--base <sha>] test:unit
  executar_testes.py banco     <saida.json> test:db

Limites (docs/seguranca/protecao-estrutural.md): código do patch roda com o mesmo usuário do
sistema. Um teste malicioso pode tentar forjar mensagens do protocolo do node:test ou mexer em
arquivos do runner; por isso a camada A roda antes, o resultado de cada passo do workflow é
definitivo, e o validador já eleva para nível 3 qualquer teste com esses padrões.
"""
import json
import os
import re
import subprocess
import sys
import tempfile

AQUI = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(AQUI))
sys.path.insert(0, AQUI)
import politica  # noqa: E402

TIMEOUT = 1200
NODE_OPTIONS = "--conditions=react-server"

# Suítes conhecidas (o workflow só escolhe entre elas; o comando é definido aqui, não no package.json)
SUITES = {
    "test:guardioes": {"camada": "guardioes", "tipo": "node_test", "arquivos": ["tests/seguranca/guardioes.test.ts"]},
    "politica_test.py": {"camada": "guardioes", "tipo": "resumo", "cmd": ["python3", "tests/seguranca/politica_test.py"]},
    "validate_patch_test.py": {"camada": "guardioes", "tipo": "resumo", "cmd": ["python3", "tests/seguranca/validate_patch_test.py"]},
    "workflow_policy_test.py": {"camada": "guardioes", "tipo": "resumo", "cmd": ["python3", "tests/seguranca/workflow_policy_test.py"]},
    "publicar_test.py": {"camada": "guardioes", "tipo": "resumo", "cmd": ["python3", "tests/seguranca/publicar_test.py"]},
    "executor_test.py": {"camada": "guardioes", "tipo": "resumo", "cmd": ["python3", "tests/seguranca/executor_test.py"]},
    "migration_ops_test.mjs": {"camada": "guardioes", "tipo": "resumo", "cmd": ["node", "tests/seguranca/migration_ops_test.mjs"]},
    "test:unit": {"camada": "patch", "tipo": "node_test", "arquivos": ["tests/unit.test.ts", "tests/correcoes/**/*.test.ts"]},
    "test:db": {"camada": "banco", "tipo": "resumo", "cmds": [["node", "tests/db.test.mjs"], ["node", "tests/migrations.test.mjs"]]},
}

# Nunca legítimo num teste (a checagem do validador é mais ampla e eleva para nível 3)
PROIBIDO_EM_TESTE = [
    ("encerra ou altera o processo", r"process\s*\.\s*(exit|exitCode|abort|kill|reallyExit)\b|process\s*\[\s*[\"'`](exit|exitCode|abort|kill|reallyExit)"),
    ("pula, deixa pendente ou isola testes (skip/todo/only)", r"\.\s*(skip|todo|only)\s*\(|\b(skip|todo|only)\s*:"),
    ("mexe no reporter, no executor ou no cache de módulos", r"node:test/reporters|\brun\s*\(\s*\{|require\s*\.\s*cache|Module\s*\.\s*_|--test"),
]
DECLARACAO = re.compile(r"(?:^|[^\w.$])(?:test|it)(?:\s*\.\s*(?:only|skip|todo))?\s*\(", re.ASCII)
RESUMO_TAP = re.compile(r"^# (tests|suites|pass|fail|cancelled|skipped|todo) (\d+)$", re.M)
LINHA_TOPO = re.compile(r"^(not ok|ok) \d+ - (.*?)(?: # (SKIP|TODO)\b.*)?$")
RESUMO_TEXTO = re.compile(r"(\d+) passaram, (\d+) falharam\s*$")


def ambiente_limpo(home):
    """Sem variáveis do runner (GITHUB_*, ACTIONS_*, tokens): só o necessário para rodar."""
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": home, "NODE_OPTIONS": NODE_OPTIONS,
            "CI": "true", "TZ": "UTC", "LANG": "C.UTF-8", "NO_COLOR": "1"}


def ambiente_confiavel():
    """Suítes da main (camada A e banco): ambiente do job sem nada que pareça credencial."""
    return {k: v for k, v in os.environ.items() if not re.search(r"TOKEN|SECRET|PASSWORD|PRIVATE|CREDENTIAL|_KEY$|^ACTIONS_", k)}


def expandir(padroes, raiz):
    import glob
    out = []
    for p in padroes:
        achados = sorted(glob.glob(os.path.join(raiz, p), recursive=True)) if any(c in p for c in "*?[") else [os.path.join(raiz, p)]
        out.extend(os.path.relpath(a, raiz) for a in achados if os.path.isfile(a))
    return out


def declaracoes(texto):
    """Quantos test()/it() estão escritos no código (comentários e strings não contam)."""
    _semc, est = politica.sanitizar(texto)
    return len(DECLARACAO.findall(est))


def proibidos(texto):
    semc, _est = politica.sanitizar(texto)
    return [motivo for motivo, rx in PROIBIDO_EM_TESTE if re.search(rx, semc, re.ASCII)]


def conferir_tap(tap, arquivos, esperado, codigo):
    """Camada C: decide sozinho se a suíte passou, a partir do TAP do processo pai."""
    c = {k: int(v) for k, v in RESUMO_TAP.findall(tap)}
    problemas = []
    if codigo != 0:
        problemas.append(f"executor saiu com código {codigo}")
    if not re.search(r"^1\.\.\d+$", tap, re.M) or "tests" not in c or "pass" not in c:
        problemas.append("relatório sem resumo final (suíte interrompida antes de terminar)")
    nomes_arquivo = {a for a in arquivos} | {os.path.abspath(os.path.join(ROOT, a)) for a in arquivos}
    pseudo = []
    for linha in tap.split("\n"):
        m = LINHA_TOPO.match(linha)
        if m and (m.group(2) in nomes_arquivo or m.group(2).endswith(tuple(arquivos))):
            pseudo.append(m.group(2))
    if pseudo:
        problemas.append("arquivo de teste terminou sem reportar os testes (encerrado ou interrompido): " + ", ".join(sorted(set(pseudo)))[:300])
    for campo in ("fail", "cancelled", "skipped", "todo"):
        if c.get(campo, 0):
            problemas.append(f"{c[campo]} teste(s) {dict(fail='falharam', cancelled='cancelados', skipped='ignorados (skip)', todo='pendentes (todo)')[campo]}")
    executados = c.get("tests", 0) - len(pseudo)
    if c.get("pass", -1) != c.get("tests", -2):
        problemas.append(f"aprovados ({c.get('pass')}) diferente de executados ({c.get('tests')})")
    if executados < esperado:
        problemas.append(f"executou {executados} teste(s), mas o código declara pelo menos {esperado}")
    return {"ok": not problemas, "problemas": problemas, "contagem": c, "executados": executados, "esperado": esperado}


def executar_node_test(arquivos, esperado, raiz=ROOT, timeout=TIMEOUT):
    """Roda node:test (via tsx da main) com relatório TAP numa pasta temporária criada aqui."""
    tmp = tempfile.mkdtemp(prefix="testes-")
    os.chmod(tmp, 0o700)
    tap_arq = os.path.join(tmp, "resultado.tap")
    tsx = os.path.join(raiz, "node_modules", ".bin", "tsx")
    cmd = [tsx, "--tsconfig", os.path.join(raiz, "tsconfig.json"), "--test", "--test-reporter=tap", f"--test-reporter-destination={tap_arq}",
           "--test-reporter=spec", "--test-reporter-destination=stdout", *arquivos]
    try:
        r = subprocess.run(cmd, cwd=raiz, env=ambiente_limpo(tmp), capture_output=True, text=True, timeout=timeout)
        codigo, saida = r.returncode, r.stdout + r.stderr
    except subprocess.TimeoutExpired as e:
        codigo, saida = 124, f"tempo esgotado ({timeout}s)\n" + str(e.stdout or "")
    tap = open(tap_arq, encoding="utf-8", errors="replace").read() if os.path.exists(tap_arq) else ""
    res = conferir_tap(tap, arquivos, esperado, codigo)
    if codigo == 124:
        res["ok"] = False
        res["problemas"].insert(0, f"tempo esgotado ({timeout}s)")
    res["saida_final"] = saida[-1500:]
    return res


def executar_resumo(cmds, raiz=ROOT, timeout=TIMEOUT):
    """Suítes com resumo próprio ("N passaram, M falharam"): código 0 E resumo com 0 falhas."""
    problemas, total = [], 0
    for cmd in cmds:
        try:
            r = subprocess.run(cmd, cwd=raiz, env=ambiente_confiavel(), capture_output=True, text=True, timeout=timeout)
            codigo, saida = r.returncode, r.stdout + r.stderr
        except subprocess.TimeoutExpired:
            problemas.append(f"{' '.join(cmd)}: tempo esgotado ({timeout}s)")
            continue
        m = RESUMO_TEXTO.search(r.stdout.rstrip())
        if codigo != 0:
            problemas.append(f"{' '.join(cmd)}: saiu com código {codigo}")
        if not m:
            problemas.append(f"{' '.join(cmd)}: sem resumo final (suíte interrompida?)")
        elif int(m.group(2)) != 0 or int(m.group(1)) == 0:
            problemas.append(f"{' '.join(cmd)}: {m.group(0)}")
        else:
            total += int(m.group(1))
        print(saida[-3000:])
    return {"ok": not problemas, "problemas": problemas, "executados": total}


def base_minima(base, arquivos):
    """Testes declarados na versão da main dos mesmos arquivos (os existentes não podem sumir)."""
    total = 0
    r = subprocess.run(["git", "ls-tree", "-r", "--name-only", base, "--", "tests"], cwd=ROOT, capture_output=True, text=True)
    na_base = [p for p in r.stdout.split() if p == "tests/unit.test.ts" or (p.startswith("tests/correcoes/") and p.endswith(".test.ts"))]
    for p in na_base:
        t = subprocess.run(["git", "show", f"{base}:{p}"], cwd=ROOT, capture_output=True, text=True).stdout
        total += declaracoes(t)
    return total, na_base


def main():
    if len(sys.argv) < 4:
        raise SystemExit(__doc__)
    camada, saida = sys.argv[1], sys.argv[2]
    resto = sys.argv[3:]
    base = None
    if "--base" in resto:
        i = resto.index("--base")
        base = resto[i + 1]
        resto = resto[:i] + resto[i + 2:]
        if not re.fullmatch(r"[0-9a-f]{40}", base):
            raise SystemExit("--base precisa ser um SHA completo")
    relatorio = {"camada": camada, "suites": [], "ok": True}
    for nome in resto:
        s = SUITES.get(nome)
        if not s or s["camada"] != camada:
            raise SystemExit(f"suíte desconhecida para a camada {camada}: {nome}")
        print(f"\n=== {camada}: {nome}")
        if s["tipo"] == "node_test":
            arquivos = expandir(s["arquivos"], ROOT)
            item = {"suite": nome, "arquivos": arquivos}
            problemas = []
            if not arquivos:
                problemas.append("nenhum arquivo de teste encontrado")
            esperado = 0
            for a in arquivos:
                t = open(os.path.join(ROOT, a), encoding="utf-8").read()
                n = declaracoes(t)
                esperado += n
                if n == 0:
                    problemas.append(f"{a}: arquivo de teste sem nenhum test() legível")
                if camada == "patch":
                    for motivo in proibidos(t):
                        problemas.append(f"{a}: {motivo}")
            if base and camada == "patch":
                minimo, na_base = base_minima(base, arquivos)
                faltando = [p for p in na_base if p not in arquivos]
                if faltando:
                    problemas.append("arquivos de teste da main sumiram: " + ", ".join(faltando))
                esperado = max(esperado, minimo)
                item["minimo_da_main"] = minimo
            res = executar_node_test(arquivos, esperado) if arquivos else {"ok": False, "problemas": [], "executados": 0, "esperado": 0}
            print(res.pop("saida_final", ""))
            res["problemas"] = problemas + res["problemas"]
            res["ok"] = res["ok"] and not problemas
            item.update(res)
        else:
            item = {"suite": nome, **executar_resumo(s.get("cmds") or [s["cmd"]])}
        relatorio["suites"].append(item)
        relatorio["ok"] = relatorio["ok"] and item["ok"]
        estado = "OK" if item["ok"] else "REPROVADA"
        print(f"--- {nome}: {estado} ({item.get('executados', 0)} executado(s)"
              + (f", esperado >= {item['esperado']}" if "esperado" in item else "") + ")")
        for p in item["problemas"]:
            print("    ✗", p)
    json.dump(relatorio, open(saida, "w"), ensure_ascii=False, indent=1)
    print("\nRESULTADO:", "aprovado" if relatorio["ok"] else "REPROVADO")
    sys.exit(0 if relatorio["ok"] else 1)


if __name__ == "__main__":
    main()
