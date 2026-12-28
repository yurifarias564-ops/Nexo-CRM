#!/usr/bin/env python3
"""13ª etapa (A12-07, A12-08, A12-09): ataca o PostgreSQL 17 de teste da CI (iniciar.sh, parar.sh, rodar.sh e o teste
da migração). Roda como usuário comum com sudo sem senha.

Uso: python3 tests/seguranca/pg17_test.py <node_modules do pg17, do root> <node absoluto, do root>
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
import json
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time

# 13ª etapa (A12-07, A12-08, A12-09): o PostgreSQL 17 de teste da CI de verdade (iniciar.sh, parar.sh, rodar.sh e o teste
# da migração), atacado. Roda como usuário comum com sudo sem senha (o runner da CI; localmente, um usuário de teste),
# nunca como root: como root, toda verificação de permissão passaria sem provar nada.
# Uso: python3 tests/seguranca/pg17_test.py <node_modules do pg17 (do root)> <node absoluto>
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PG = os.path.join(ROOT, ".github", "ops", "pg17")
SUDO = "/usr/bin/sudo"
passed = failed = 0


def check(nome, cond, detalhe=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {nome}")
    else:
        failed += 1
        print(f"  ✗ {nome} — {str(detalhe)[:300]}")


def limite(nome, demonstrado, detalhe=""):
    """Risco residual DEMONSTRADO (não é aprovação): a condição precisa ocorrer para o limite estar descrito certo."""
    global passed, failed
    if demonstrado:
        passed += 1
        print(f"  ⚠ LIMITE demonstrado: {nome}")
    else:
        failed += 1
        print(f"  ✗ LIMITE não se confirmou como descrito: {nome} — {detalhe}")


AMB = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": os.environ.get("HOME", "/tmp")}


def iniciar(nm, node, extra=None):
    r = subprocess.run(["/bin/bash", os.path.join(PG, "iniciar.sh"), nm, node], capture_output=True, text=True, env={**AMB, **(extra or {})}, timeout=180)
    v = {}
    if r.returncode == 0:
        for linha in r.stdout.splitlines():
            k, _, val = linha.partition("=")
            v[k] = val
    return r, v


def parar(d, extra=None):
    return subprocess.run(["/bin/bash", os.path.join(PG, "parar.sh"), d], capture_output=True, text=True, env={**AMB, **(extra or {})}, timeout=120)


def pastas():
    return {n for n in os.listdir("/tmp") if re.fullmatch(r"pg17-[0-9a-f]{8}", n)}


def usuarios():
    return {l.split(":")[0] for l in open("/etc/passwd") if re.match(r"pgt[0-9a-f]{8}:", l)}


def vivo(pid):
    try:
        return open(f"/proc/{pid}/stat").read().rsplit(") ", 1)[1][0] != "Z"   # A14-01: depois do ÚLTIMO ") "
    except OSError:
        return False


def conecta(porta, usuario, senha=None, host="127.0.0.1", nm=None, node=None):
    cod = ("const pg=(await import(process.argv[1])).default;const c=new pg.Client({host:process.argv[2],port:+process.argv[3],"
           "user:process.argv[4],password:process.argv[5]||undefined,database:'postgres',connectionTimeoutMillis:4000});"
           "try{await c.connect();await c.end();console.log('ok')}catch(e){console.log('recusado')}")
    r = subprocess.run([node, "--input-type=module", "-e", cod, os.path.join(nm, "pg", "lib", "index.js"), host, str(porta), usuario, senha or ""],
                       capture_output=True, text=True, env=AMB, timeout=30)
    return r.stdout.strip() == "ok"


def mig(nm, node, env):
    return subprocess.run([node, os.path.join(ROOT, "tests", "seguranca", "migration_ops_test.mjs")], capture_output=True, text=True, cwd=ROOT,
                          env={**AMB, "MIG_PG_MODULE": os.path.join(nm, "pg", "lib", "index.js"), **env}, timeout=600)


def main():
    if len(sys.argv) != 3:
        print("uso: pg17_test.py <node_modules do pg17> <node>")
        return 2
    nm, node = sys.argv[1], sys.argv[2]
    if os.geteuid() == 0:
        print("✗ este teste precisa rodar como usuário comum (com sudo sem senha): como root nada é provado")
        return 1
    antes_p, antes_u = pastas(), usuarios()

    print("# A12-07: falha fechada do iniciar.sh")
    for nome, args, extra in (("node_modules sem os binários", ("/nao/existe", node), None),
                              ("node por caminho relativo", (nm, "node"), None),
                              ("versão diferente da exigida (instância criada e desfeita)", (nm, node), {"PGTESTE_VERSAO_ESPERADA": "16"})):
        r, v = iniciar(*args, extra=extra)
        check(f"A12-07: iniciar.sh com {nome} → código ≠ 0 e nenhuma variável impressa", r.returncode != 0 and not r.stdout.strip(), r.stderr[-200:])
        check(f"A12-07: iniciar.sh com {nome} → nenhuma pasta nem usuário restante", pastas() == antes_p and usuarios() == antes_u,
              (pastas() - antes_p, usuarios() - antes_u))
    # A12-05 no PostgreSQL de teste: ferramentas plantadas no PATH de quem chama não são usadas (o script fixa o PATH e
    # chama sudo, python3 etc. por caminho absoluto)
    with tempfile.TemporaryDirectory() as t:
        marca = os.path.join(t, "usado")
        for f in ("sudo", "python3", "od", "stat", "mkdir", "id", "useradd", "env", "tee", "install"):
            open(os.path.join(t, f), "w").write(f"#!/bin/sh\necho {f} >> {marca}\nexit 1\n")
            os.chmod(os.path.join(t, f), 0o755)
        r, v = iniciar(nm, node, {"PATH": t + ":/usr/bin:/bin"})
        check("A12-05: iniciar.sh com sudo/python3/od/stat/... falsos no início do PATH → nenhum é usado e a instância sobe",
              r.returncode == 0 and not os.path.exists(marca), (open(marca).read() if os.path.exists(marca) else "") + r.stderr[-150:])
        if v:
            rp = parar(v["PGTESTE_DIR"], {"PATH": t + ":/usr/bin:/bin"})
            check("A12-05: parar.sh com ferramentas falsas no PATH → nenhuma é usada e encerra", rp.returncode == 0 and not os.path.exists(marca), rp.stderr[-150:])

    # rodar.sh (o passo da CI) com iniciar.sh quebrado: falha e o teste da migração não roda
    with tempfile.TemporaryDirectory() as t:
        r = subprocess.run(["/bin/bash", os.path.join(PG, "rodar.sh"), "/nao/existe", node], capture_output=True, text=True, env=AMB, cwd=ROOT, timeout=120)
        check("A12-07: passo da CI (rodar.sh) com iniciar.sh falhando → código ≠ 0", r.returncode != 0, r.stdout[-200:] + r.stderr[-200:])
        check("A12-07: passo da CI com iniciar.sh falhando → o teste da migração não roda (nenhum motor, nem PGlite)", "# motor:" not in r.stdout + r.stderr,
              r.stdout[-200:])
        check("A12-07: passo da CI com iniciar.sh falhando → nenhuma pasta nem usuário restante", pastas() == antes_p and usuarios() == antes_u)

    print("# A13-04: a saída do iniciar.sh é lida como dados (ler_saida.sh), nunca executada")
    ler = os.path.join(PG, "ler_saida.sh")
    with tempfile.TemporaryDirectory() as t:
        marca = os.path.join(t, "executou")
        bin_ = f"{nm}/@embedded-postgres/linux-x64/native/bin"
        base = {"PGTESTE_DIR": "/tmp/pg17-0123abcd", "PGTESTE_BIN": bin_, "PGTESTE_USUARIO": "pgt0123abcd", "PGTESTE_PORTA": "5433", "PGTESTE_PID": "4242",
                "PGTESTE_VERSAO": "17.11", "PGTESTE_SOCKET": "/tmp/pg17-0123abcd/srv/sock", "MIG_PG_URL": "postgres://migracao@127.0.0.1:5433/teste",
                "MIG_PG_SENHA_ARQ": "/tmp/pg17-0123abcd/cli/senha"}
        texto = lambda d: "".join(f"{k}={v}\n" for k, v in d.items())

        def le(saida):
            cod = 'set -u; . "$1"; if ler_saida_iniciar "$2" "$3"; then printf "%s|%s|%s" "$PGTESTE_DIR" "$PGTESTE_BIN" "$MIG_PG_URL"; else exit 1; fi'
            return subprocess.run(["/bin/bash", "-c", cod, "x", ler, nm, saida], capture_output=True, text=True, env={**AMB, "MARCA": marca}, timeout=30)
        r = le(texto(base))
        check("A13-04: saída legítima → aceita e exportada sem alteração", r.returncode == 0 and r.stdout == f"/tmp/pg17-0123abcd|{bin_}|postgres://migracao@127.0.0.1:5433/teste", r.stderr)
        ataques = {
            "substituição de comando $(...) em PGTESTE_BIN": {**base, "PGTESTE_BIN": f"$(id > {marca})"},
            "substituição de comando com crases": {**base, "PGTESTE_BIN": f"`touch {marca}`"},
            "substituição dentro de um caminho plausível": {**base, "PGTESTE_BIN": bin_ + f"$(touch {marca})"},
            "expansão ${...} em PGTESTE_VERSAO": {**base, "PGTESTE_VERSAO": "${PATH}"},
            "ponto e vírgula e comando": {**base, "PGTESTE_PID": f"1; touch {marca}"},
            "PGTESTE_BIN fora do node_modules dado": {**base, "PGTESTE_BIN": "/tmp/outro/bin"},
            "socket fora da pasta da instância": {**base, "PGTESTE_SOCKET": "/tmp/pg17-ffffffff/srv/sock"},
            "usuário de outra instância": {**base, "PGTESTE_USUARIO": "pgtffffffff"},
            "porta da URL diferente": {**base, "MIG_PG_URL": "postgres://migracao@127.0.0.1:6000/teste"},
            "URL com senha": {**base, "MIG_PG_URL": "postgres://migracao:x@127.0.0.1:5433/teste"},
            "porta acima de 65535": {**base, "PGTESTE_PORTA": "70000", "MIG_PG_URL": "postgres://migracao@127.0.0.1:70000/teste"},
        }
        for nome, d in ataques.items():
            r = le(texto(d))
            check(f"A13-04: {nome} → recusada e nada executado", r.returncode != 0 and not os.path.exists(marca), r.stdout + r.stderr[-150:])
        brutos = {
            "chave extra (PATH)": texto(base) + "PATH=/tmp/x\n",
            "chave extra (LD_PRELOAD)": texto(base) + f"LD_PRELOAD={marca}\n",
            "chave repetida": texto(base) + "PGTESTE_PID=4243\n",
            "chave ausente": texto({k: v for k, v in base.items() if k != "PGTESTE_PID"}),
            "linha no formato antigo (export ...)": "export " + " ".join(f"{k}={v}" for k, v in base.items()) + "\n",
            "linha com export injetado": texto(base) + f"export X=$(touch {marca})\n",
            "retorno de carro no fim da linha": texto(base).replace("\n", "\r\n"),
            "linha em branco a mais com comando": texto(base) + f"\n$(touch {marca})\n",
            "nome de variável minúsculo": texto(base) + "pgteste_dir=/tmp/pg17-0123abcd\n",
            "espaço antes do igual": texto(base).replace("PGTESTE_PID=", "PGTESTE_PID ="),
        }
        for nome, txt in brutos.items():
            r = le(txt)
            check(f"A13-04: {nome} → recusada e nada executado", r.returncode != 0 and not os.path.exists(marca), r.stdout + r.stderr[-150:])
        codigo_rodar = open(os.path.join(PG, "rodar.sh"), encoding="utf-8").read()
        linhas = [l.split("#", 1)[0] for l in codigo_rodar.splitlines()]
        check("A13-04: rodar.sh, iniciar.sh, ler_saida.sh e parar.sh não usam eval em nenhum lugar",
              all(not re.search(r"(^|[\s;&|(])eval\b", l.split("#", 1)[0]) for f in ("rodar.sh", "iniciar.sh", "ler_saida.sh", "parar.sh")
                  for l in open(os.path.join(PG, f), encoding="utf-8").read().splitlines()) and any("ler_saida_iniciar" in l for l in linhas))

    print("# A12-08: duas execuções simultâneas")
    res = {}
    th = [threading.Thread(target=lambda k=k: res.__setitem__(k, iniciar(nm, node))) for k in ("A", "B")]
    for x in th:
        x.start()
    for x in th:
        x.join()
    (ra, a), (rb, b) = res["A"], res["B"]
    check("A12-08: as duas instâncias sobem", ra.returncode == 0 and rb.returncode == 0 and a and b, ra.stderr[-200:] + rb.stderr[-200:])
    if not (a and b):
        for v in (a, b):
            if v:
                parar(v["PGTESTE_DIR"])
        print(f"\n{passed} passaram, {failed} falharam")
        return 1
    try:
        check("A12-08: pastas, usuários do sistema e portas diferentes",
              a["PGTESTE_DIR"] != b["PGTESTE_DIR"] and a["PGTESTE_USUARIO"] != b["PGTESTE_USUARIO"] and a["PGTESTE_PORTA"] != b["PGTESTE_PORTA"])
        check("A12-08: a URL impressa não leva senha", all("@" in v["MIG_PG_URL"] and ":" not in v["MIG_PG_URL"].split("//")[1].split("@")[0] for v in (a, b)))
        for x, y in ((a, b), (b, a)):
            try:
                os.stat(os.path.join(x["PGTESTE_SOCKET"], f".s.PGSQL.{x['PGTESTE_PORTA']}"))
                alcanca = True
            except PermissionError:
                alcanca = False
            except OSError:
                alcanca = True
            check(f"A12-08: o usuário do job não alcança o socket do superusuário de {x['PGTESTE_USUARIO']}", not alcanca)
            check(f"A12-08: superusuário de {x['PGTESTE_USUARIO']} pelo socket → recusado", not conecta(x["PGTESTE_PORTA"], x["PGTESTE_USUARIO"], host=x["PGTESTE_SOCKET"], nm=nm, node=node))
            check(f"A12-08: superusuário de {x['PGTESTE_USUARIO']} por TCP → recusado", not conecta(x["PGTESTE_PORTA"], x["PGTESTE_USUARIO"], nm=nm, node=node))
            sy = open(y["MIG_PG_SENHA_ARQ"]).read()
            check("A12-08: a senha de uma execução não abre a outra instância", not conecta(x["PGTESTE_PORTA"], "migracao", sy, nm=nm, node=node))
            sx = open(x["MIG_PG_SENHA_ARQ"]).read()
            check("A12-08: a senha da própria execução abre a própria instância (controle)", conecta(x["PGTESTE_PORTA"], "migracao", sx, nm=nm, node=node))
            pid = x["PGTESTE_PID"]
            try:
                open(f"/proc/{pid}/environ", "rb").read()
                legivel = True
            except PermissionError:
                legivel = False
            check(f"A12-08: o ambiente do postmaster de {x['PGTESTE_USUARIO']} não é legível pelo usuário do job", not legivel)
            amb = subprocess.run([SUDO, "-n", "/usr/bin/cat", f"/proc/{pid}/environ"], capture_output=True).stdout
            check("A12-08: a senha não está no ambiente do postmaster (conferido como root)", amb and sx.encode() not in amb)
            fora = [p for p in os.listdir("/proc") if p.isdigit() and os.stat(f"/proc/{p}").st_uid == os.getuid()]
            vazou = []
            for p in fora:
                try:
                    if sx.encode() in open(f"/proc/{p}/environ", "rb").read() or sx.encode() in open(f"/proc/{p}/cmdline", "rb").read():
                        vazou.append(p)
                except OSError:
                    pass
            check("A12-08: a senha não está no ambiente nem na linha de comando de nenhum processo do usuário do job", not vazou, vazou)
            st = os.stat(x["MIG_PG_SENHA_ARQ"])
            check("A12-08: arquivo de senha 0600 do usuário do job", st.st_mode & 0o077 == 0 and st.st_uid == os.getuid())
        limite("duas execuções com o MESMO usuário do sistema leem o arquivo de senha uma da outra (0600 protege de outros "
               "usuários, não do mesmo); com a senha, a outra execução entra como migracao (sem superusuário) na instância alheia",
               os.access(b["MIG_PG_SENHA_ARQ"], os.R_OK))
        # o teste da migração inteiro contra A, com B no ar ao mesmo tempo; depois B continua respondendo
        r = mig(nm, node, {"MIG_PG_EXIGE": "17", "MIG_PG_ESPERA_SEM_SUPERUSUARIO": "1", **{k: a[k] for k in ("MIG_PG_URL", "MIG_PG_SENHA_ARQ", "PGTESTE_SOCKET", "PGTESTE_USUARIO", "PGTESTE_PORTA", "PGTESTE_DIR")}})
        check("A12-08: teste da migração na instância A com B no ar → passa", r.returncode == 0 and f"instância {a['PGTESTE_DIR']}" in r.stdout, r.stdout[-300:] + r.stderr[-200:])

        print("# A12-07: o teste da migração não cai no PGlite")
        base = {"MIG_PG_EXIGE": "17"}
        casos = (("MIG_PG_EXIGE sem MIG_PG_URL", {**base}, "vazia ou inválida"),
                 ("MIG_PG_URL vazia", {**base, "MIG_PG_URL": ""}, "vazia ou inválida"),
                 ("MIG_PG_URL vazia, sem MIG_PG_EXIGE", {"MIG_PG_URL": ""}, "vazia ou inválida"),
                 ("MIG_PG_URL inválida", {**base, "MIG_PG_URL": "nada"}, "vazia ou inválida"),
                 ("MIG_PG_URL com senha", {**base, "MIG_PG_URL": f"postgres://migracao:x@127.0.0.1:{a['PGTESTE_PORTA']}/teste"}, "não pode levar senha"),
                 ("porta sem servidor", {**base, "MIG_PG_URL": f"postgres://migracao@127.0.0.1:{livre()}/teste", "MIG_PG_SENHA_ARQ": a["MIG_PG_SENHA_ARQ"]}, "não conectou"),
                 ("versão diferente da exigida", {"MIG_PG_EXIGE": "16", "MIG_PG_URL": a["MIG_PG_URL"], "MIG_PG_SENHA_ARQ": a["MIG_PG_SENHA_ARQ"]}, "exigido 16"),
                 ("instância diferente da informada (porta de B, PGTESTE_PORTA de A)", {**base, "MIG_PG_URL": b["MIG_PG_URL"], "MIG_PG_SENHA_ARQ": b["MIG_PG_SENHA_ARQ"], "PGTESTE_PORTA": a["PGTESTE_PORTA"]}, "esperada"),
                 ("ESPERA_SEM_SUPERUSUARIO sem MIG_PG_EXIGE", {"MIG_PG_ESPERA_SEM_SUPERUSUARIO": "1"}, "sem MIG_PG_EXIGE"))
        for nome, env, msg in casos:
            r = mig(nm, node, env)
            saida = r.stdout + r.stderr
            check(f"A12-07: {nome} → falha, sem PGlite", r.returncode != 0 and msg in saida and "motor: PGlite" not in saida and "passaram" not in saida, saida[-200:])

        print("# A12-09: encerramento conferido")
        # tempo esgotado: postmaster parado com SIGSTOP não atende ao pedido de encerramento → forçado, nada sobra
        subprocess.run([SUDO, "-n", "/usr/bin/kill", "-STOP", b["PGTESTE_PID"]], check=True)
        t0 = time.time()
        r = parar(b["PGTESTE_DIR"], {"PGTESTE_PARAR_TIMEOUT": "2"})
        check("A12-09: postmaster que não encerra no prazo → forçado (SIGKILL) e parar.sh só sai com 0 depois que nada do usuário resta",
              r.returncode == 0 and "forçando" in r.stderr and not vivo(b["PGTESTE_PID"]) and b["PGTESTE_USUARIO"] not in usuarios() and not os.path.exists(b["PGTESTE_DIR"]),
              r.stderr[-200:])
        check("A12-09: o prazo é respeitado (não espera indefinidamente)", time.time() - t0 < 30)
        check("A12-08: encerrar B não derruba A", conecta(a["PGTESTE_PORTA"], "migracao", open(a["MIG_PG_SENHA_ARQ"]).read(), nm=nm, node=node))
        # sobrevivente: um processo zumbi do usuário da instância (o pai, do root, não o recolhe) não pode ser morto
        uid = int(subprocess.run(["/usr/bin/id", "-u", a["PGTESTE_USUARIO"]], capture_output=True, text=True).stdout)
        pai = subprocess.Popen([SUDO, "-n", "/usr/bin/python3", "-I", "-B", "-X", "pycache_prefix=/dev/null/sem-bytecode", "-c",
                                "import os,sys,time\nuid=int(sys.argv[1])\np=os.fork()\nif p==0:\n os.setgroups([]); os.setgid(uid); os.setuid(uid); os._exit(0)\nprint(p,flush=True)\ntime.sleep(120)",
                                str(uid)], stdout=subprocess.PIPE, text=True)
        zumbi = pai.stdout.readline().strip()
        time.sleep(0.5)
        r = parar(a["PGTESTE_DIR"], {"PGTESTE_PARAR_TIMEOUT": "5"})
        check("A12-09: processo do usuário da instância que sobrevive ao SIGKILL → parar.sh sai com 1 e não apaga nada",
              r.returncode == 1 and "ainda vivos" in r.stderr and zumbi in r.stderr and os.path.isdir(a["PGTESTE_DIR"]) and a["PGTESTE_USUARIO"] in usuarios(), r.stderr[-200:])
        check("A12-09: o postmaster foi encerrado mesmo assim", not vivo(a["PGTESTE_PID"]))
        subprocess.run([SUDO, "-n", "/usr/bin/kill", "-KILL", str(pai.pid)], check=False)
        subprocess.run([SUDO, "-n", "/usr/bin/pkill", "-KILL", "-f", "import os,sys,time"], check=False)
        pai.wait(timeout=30)
        time.sleep(0.5)
        r = parar(a["PGTESTE_DIR"])
        check("A12-09: sem o sobrevivente, nova chamada conclui (pasta e usuário removidos)",
              r.returncode == 0 and not os.path.exists(a["PGTESTE_DIR"]) and a["PGTESTE_USUARIO"] not in usuarios(), r.stderr[-200:])
        r = parar(a["PGTESTE_DIR"])
        check("A12-09: parar.sh de novo depois de concluído → 0 (idempotente)", r.returncode == 0, r.stderr[-200:])
    finally:
        for v in (a, b):
            if os.path.exists(v["PGTESTE_DIR"]) or v["PGTESTE_USUARIO"] in usuarios():
                parar(v["PGTESTE_DIR"])

    print("# A13-06: identidade comprovada, execução dona e memória compartilhada")
    ini = os.path.join(PG, "iniciar.sh")
    # 1) instância de outra execução VIVA: parar.sh chamado por quem não é ela (nem descendente) não remove nada
    dono = subprocess.Popen(["/bin/bash", "-c", f'S=$(PGTESTE_DONO=$$ bash {ini} {nm} {node}) || exit 1; printf "%s\\n" "$S"; exec sleep 300'],
                            stdout=subprocess.PIPE, text=True, env=AMB)
    v = {}
    for _ in range(9):
        linha = dono.stdout.readline().strip()
        k, _, val = linha.partition("=")
        v[k] = val
    try:
        check("A13-06: instância criada por outra execução (processo dono vivo)", "PGTESTE_DIR" in v and os.path.basename(v["PGTESTE_DIR"]).startswith("pg17-"), str(v)[:150])
        r = parar(v["PGTESTE_DIR"])
        check("A13-06: parar.sh de quem não é a execução dona → 1, e a instância continua inteira",
              r.returncode == 1 and "outra execução viva" in r.stderr and vivo(v["PGTESTE_PID"]) and v["PGTESTE_USUARIO"] in usuarios(), r.stderr[-200:])
    finally:
        dono.kill()
        dono.wait(30)
    r = parar(v["PGTESTE_DIR"])
    check("A13-06: com a execução dona morta, a instância órfã é encerrada e removida", r.returncode == 0 and not vivo(v["PGTESTE_PID"])
          and v["PGTESTE_USUARIO"] not in usuarios() and not os.path.exists(v["PGTESTE_DIR"]), r.stderr[-200:])
    # 2) usuário pgt<8 hex> alheio, sem registro de identidade (ou com comentário forjado): nunca é removido
    for nome, comentario in (("sem comentário", None), ("com o comentário forjado", True)):
        ida = os.urandom(4).hex()
        u, d = "pgt" + ida, "/tmp/pg17-" + ida
        cmd = [SUDO, "-n", "/usr/sbin/useradd", "--system", "--no-create-home", "--shell", "/usr/sbin/nologin"]
        if comentario:
            cmd += ["--comment", f"nexo-pg17 {d}"]
        subprocess.run(cmd + [u], check=True)
        try:
            r = parar(d)
            check(f"A13-06: usuário {u} alheio ({nome}), pasta inexistente e sem registro → 1 e o usuário continua", r.returncode == 1 and u in usuarios(), r.stderr[-200:])
        finally:
            subprocess.run([SUDO, "-n", "/usr/sbin/userdel", u], capture_output=True)
    # registro de outra pasta para o mesmo usuário → recusado
    ida = os.urandom(4).hex()
    reg = f"/run/nexo-pg17/pgt{ida}"
    subprocess.run([SUDO, "-n", "/usr/bin/install", "-d", "-m", "0700", "-o", "root", "-g", "root", "/run/nexo-pg17"], check=True)
    subprocess.run([SUDO, "-n", "/bin/sh", "-c", f"umask 077; echo /tmp/pg17-ffffffff 1 1 0 > {reg}"], check=True)
    try:
        r = parar("/tmp/pg17-" + ida)
        check("A13-06: registro que aponta outra pasta → 1 e nada removido", r.returncode == 1 and "outra pasta" in r.stderr, r.stderr[-150:])
    finally:
        subprocess.run([SUDO, "-n", "/usr/bin/rm", "-f", reg])
    # 3) memória compartilhada depois de SIGKILL: só a do uid da instância é removida
    r_, e = iniciar(nm, node)
    check("A13-06: instância para o teste de memória compartilhada", r_.returncode == 0 and bool(e), r_.stderr[-150:])
    if e:
        uid = int(subprocess.run(["/usr/bin/id", "-u", e["PGTESTE_USUARIO"]], capture_output=True, text=True).stdout)

        def ipc_do(u_):
            n = sum(1 for f in os.listdir("/dev/shm") if os.stat(os.path.join("/dev/shm", f)).st_uid == u_)
            for tipo, c in (("shm", 7), ("sem", 4), ("msg", 7)):
                try:
                    n += sum(1 for l in open(f"/proc/sysvipc/{tipo}").read().splitlines()[1:] if l.split()[c] == str(u_))
                except OSError:
                    pass
            return n
        alheio_shm = "/dev/shm/PostgreSQL.4242" + str(os.getpid())
        open(alheio_shm, "w").write("x")
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        seg = libc.shmget(0, 4096, 0o600 | 0o1000)   # IPC_PRIVATE, IPC_CREAT, do usuário do job
        try:
            subprocess.run([SUDO, "-n", "/usr/bin/pkill", "-KILL", "-u", str(uid)], check=False)
            for _ in range(50):
                if not subprocess.run(["pgrep", "-u", str(uid)], capture_output=True).stdout.strip():
                    break
                time.sleep(0.2)
            antes = ipc_do(uid)
            check("A13-06: reprodução — depois do SIGKILL, fica memória compartilhada do uid da instância", antes > 0, str(antes))
            r = parar(e["PGTESTE_DIR"])
            check("A13-06: parar.sh remove a memória compartilhada (POSIX e System V) do uid da instância antes de remover o usuário",
                  r.returncode == 0 and ipc_do(uid) == 0 and e["PGTESTE_USUARIO"] not in usuarios(), r.stderr[-200:])
            check("A13-06: memória compartilhada de outro uid (mesmo com nome PostgreSQL.*) não é tocada",
                  os.path.exists(alheio_shm) and seg >= 0 and any(l.split()[1] == str(seg) for l in open("/proc/sysvipc/shm").read().splitlines()[1:]))
        finally:
            os.unlink(alheio_shm)
            if seg >= 0:
                libc.shmctl(seg, 0, None)   # IPC_RMID
            if os.path.exists(e["PGTESTE_DIR"]) or e["PGTESTE_USUARIO"] in usuarios():
                parar(e["PGTESTE_DIR"])

    print("# A14-01: execução dona forjada pelo nome do processo (comm) em /proc/<pid>/stat")
    proc_sh = os.path.join(os.path.dirname(PG), "proc.sh")
    # unidade: proc_campos lê os campos depois do ÚLTIMO ") ", qualquer que seja o nome
    for nome in ("a) S 1 x", "x) R 77 1 1 ", "a b c", ")))", "( ) ( )", "nome normal"):
        cod = ('n=$1; printf "%s" "$n" > /proc/$$/comm; . "$2"; proc_campos $$ || exit 9; '
               'printf "%s %s" "$PROC_PPID" "$PROC_INICIO"')
        r = subprocess.run(["/bin/bash", "-c", cod, "x", nome, proc_sh], capture_output=True, text=True, env=AMB, timeout=30)
        pai = os.getpid()
        real = open(f"/proc/{r.stdout.split()[0]}/stat").read() if r.returncode == 0 and r.stdout.split() else ""
        check(f"A14-01: proc_campos com nome {nome!r} → PPID verdadeiro (o deste teste)", r.returncode == 0 and r.stdout.split()[0] == str(pai), r.stdout + r.stderr)
    r = subprocess.run(["/bin/bash", "-c", '. "$1"; proc_campos 999999999; echo $?', "x", proc_sh], capture_output=True, text=True, env=AMB)
    check("A14-01: proc_campos de processo inexistente → 1 (não existe)", r.stdout.strip() == "1", r.stdout)
    r = subprocess.run(["/bin/bash", "-c", '. "$1"; proc_campos abc; echo $?; proc_campos 0; echo $?', "x", proc_sh], capture_output=True, text=True, env=AMB)
    check("A14-01: proc_campos com PID inválido → 2 (fora do formato)", r.stdout.split() == ["2", "2"], r.stdout)

    def instancia_com_dono():
        dono = subprocess.Popen(["/bin/bash", "-c", f'S=$(PGTESTE_DONO=$$ bash {ini} {nm} {node}) || exit 1; printf "%s\\n" "$S"; exec sleep 300'],
                                stdout=subprocess.PIPE, text=True, env=AMB)
        v = {}
        for _ in range(9):
            k, _, val = dono.stdout.readline().strip().partition("=")
            v[k] = val
        return dono, v
    antigo = os.path.join(tempfile.mkdtemp(prefix="a1401-"), "parar_antigo.sh")
    velho = subprocess.run(["git", "-c", "safe.directory=*", "show", "4037a832507355c833704470ad15a95e98b5d7fe:.github/ops/pg17/parar.sh"], cwd=ROOT, capture_output=True, text=True)
    if velho.returncode == 0:
        open(antigo, "w").write(velho.stdout)
    for rotulo, script in (("parar.sh de 4037a83 (reprodução)", antigo), ("parar.sh atual", os.path.join(PG, "parar.sh"))):
        if not os.path.exists(script):
            print(f"  (não executado: {rotulo} indisponível)")
            continue
        dono, v = instancia_com_dono()
        try:
            dp = str(dono.pid)
            # o atacante: um bash que NÃO descende do dono, com o nome forjado para parecer filho dele
            ataque = f'printf "%s" "a) S {dp} x" > /proc/$$/comm; bash "$1" "$2"; echo "rc=$?"'
            r = subprocess.run(["/bin/bash", "-c", ataque, "x", script, v.get("PGTESTE_DIR", "")], capture_output=True, text=True, env=AMB, timeout=120)
            viva = vivo(v.get("PGTESTE_PID", "0")) and v.get("PGTESTE_USUARIO") in usuarios() and dono.poll() is None
            if script == antigo:
                check(f"A14-01: {rotulo} — o nome forjado faz outra execução remover a instância viva do dono", not viva and "rc=0" in r.stdout, r.stdout + r.stderr[-150:])
            else:
                check(f"A14-01: {rotulo} — nome forjado não engana: 1 e a instância viva do dono continua inteira",
                      viva and "rc=1" in r.stdout and "outra execução viva" in r.stderr, r.stdout + r.stderr[-200:])
                for nome in ("a b c", "x) R 1 1 1", ")))) "):
                    r2 = subprocess.run(["/bin/bash", "-c", f'printf "%s" "$3" > /proc/$$/comm; bash "$1" "$2"; echo "rc=$?"', "x", script,
                                         v["PGTESTE_DIR"], nome], capture_output=True, text=True, env=AMB, timeout=120)
                    check(f"A14-01: atacante com nome {nome!r} → 1 e a instância continua", "rc=1" in r2.stdout and vivo(v["PGTESTE_PID"]), r2.stdout + r2.stderr[-150:])
                # registro adulterado: uid do dono trocado (o dono vivo não confere com o registro) → recusado
                reg = f"/run/nexo-pg17/{v['PGTESTE_USUARIO']}"
                orig = subprocess.run([SUDO, "-n", "/usr/bin/cat", reg], capture_output=True, text=True).stdout
                d_, p_, i_, u_ = orig.split()
                for desc, novo in (("uid do dono trocado", f"{d_} {p_} {i_} {int(u_) + 1}\n"), ("campo a mais", f"{d_} {p_} {i_} {u_} extra\n"),
                                   ("início trocado (PID reaproveitado → órfã) com o dono vivo", None)):
                    if novo is None:
                        continue
                    subprocess.run([SUDO, "-n", "/bin/sh", "-c", 'umask 077; printf "%s" "$2" > "$1"', "sh", reg, novo], check=True)
                    r3 = subprocess.run(["/bin/bash", script, v["PGTESTE_DIR"]], capture_output=True, text=True, env=AMB, timeout=120)
                    check(f"A14-01: registro adulterado ({desc}) → 1 e nada removido", r3.returncode == 1 and vivo(v["PGTESTE_PID"]), r3.stderr[-150:])
                subprocess.run([SUDO, "-n", "/bin/sh", "-c", 'umask 077; printf "%s" "$2" > "$1"', "sh", reg, orig], check=True)
        finally:
            dono.kill()
            dono.wait(30)
            if v.get("PGTESTE_DIR") and (os.path.exists(v["PGTESTE_DIR"]) or v.get("PGTESTE_USUARIO") in usuarios()):
                parar(v["PGTESTE_DIR"])
    # PID reaproveitado: o registro aponta um PID vivo, mas com outro início → é órfã (ninguém se passa pelo dono)
    dono, v = instancia_com_dono()
    try:
        reg = f"/run/nexo-pg17/{v['PGTESTE_USUARIO']}"
        d_, p_, i_, u_ = subprocess.run([SUDO, "-n", "/usr/bin/cat", reg], capture_output=True, text=True).stdout.split()
        subprocess.run([SUDO, "-n", "/bin/sh", "-c", 'umask 077; printf "%s" "$2" > "$1"', "sh", reg, f"{d_} {p_} {int(i_) + 1} {u_}\n"], check=True)
        r = parar(v["PGTESTE_DIR"])
        check("A14-01: PID do dono vivo mas com outro início (PID reaproveitado) → tratada como órfã e removida", r.returncode == 0 and not os.path.exists(v["PGTESTE_DIR"]), r.stderr[-150:])
    finally:
        dono.kill()
        dono.wait(30)
        if os.path.exists(v.get("PGTESTE_DIR", "/nao")) or v.get("PGTESTE_USUARIO") in usuarios():
            parar(v["PGTESTE_DIR"])

    print("# A12-09/A12-10: parar.sh não toca no que não é de iniciar.sh")
    with tempfile.TemporaryDirectory() as t:
        alheia = "/tmp/pg17-" + os.urandom(4).hex()
        os.mkdir(alheia)
        open(os.path.join(alheia, "dado"), "w").write("x")
        r = parar(alheia)
        check("A12-09: pasta com o formato certo mas que não é do root → recusada e intacta", r.returncode == 1 and os.path.isfile(os.path.join(alheia, "dado")), r.stderr[-150:])
        shutil.rmtree(alheia)
        outra = "/tmp/pg17-" + os.urandom(4).hex()
        subprocess.run([SUDO, "-n", "/usr/bin/mkdir", "-m", "0755", outra], check=True)
        subprocess.run([SUDO, "-n", "/usr/bin/sh", "-c", f"echo pgt00000000 1 0 1 > {outra}/.dono"], check=True)
        r = parar(outra)
        check("A12-09: marca que aponta outro usuário → recusada e intacta", r.returncode == 1 and os.path.isfile(os.path.join(outra, ".dono")), r.stderr[-150:])
        subprocess.run([SUDO, "-n", "/usr/bin/rm", "-rf", "--", outra], check=True)
        for ruim in ("/tmp/pg17-../etc", "/tmp/pg17-ABCDEFGH", "/etc", "/tmp/pg17-0000000"):
            r = parar(ruim)
            check(f"A12-09: caminho fora do formato ({ruim}) → recusado", r.returncode == 1)
    check("nenhuma pasta nem usuário do PostgreSQL de teste restante ao fim", pastas() == antes_p and usuarios() == antes_u, (pastas() - antes_p, usuarios() - antes_u))
    print(f"\n{passed} passaram, {failed} falharam")
    return 1 if failed else 0


def livre():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


if __name__ == "__main__":
    sys.exit(main())
