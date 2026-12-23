#!/usr/bin/env python3
"""Peças root da área isolada (auditoria 8 do PR #7). O executor copia este arquivo para fora do repositório testado,
somente leitura, e o PID 1 da área (root dentro dos namespaces novos) o executa. Nenhum código do patch roda aqui.

  area.py raiz      Raiz mínima (N6). Monta num tmpfs novo só o que a área usa (/usr e /etc somente leitura, o
                    repositório, o node, os lançadores, alguns dispositivos), troca a raiz (pivot_root) e desmonta a
                    antiga. Nada do host fica visível: /opt, /var, /home, sockets e FIFOs do runner somem. Depois
                    confere: toda montagem é somente leitura (menos /tmp e /run, tmpfs novos) e não existe FIFO, socket
                    nem dispositivo em /etc, no repositório, no node ou na entrada. Qualquer falha: código 90, nada roda.

  area.py fabrica   Fábrica de sessões da camada A (N1, N5). Lê pedidos do processo confiável (descritor 8) e, para
                    cada um, abre uma sessão num namespace PRÓPRIO de processos, montagem, rede e IPC:
                      - o PID 1 da sessão é um processo root deste arquivo (não o código do patch); quando a sessão
                        termina, ele morre e o kernel encerra TODOS os processos e threads do namespace, em qualquer
                        estado (inclusive o processo cuja thread principal saiu e outra continua: N1);
                      - o encerramento é conferido: o PID 1 da sessão precisa ser recolhido em 5 s e, depois, nenhuma
                        tarefa (thread) pode restar no namespace nem com o UID da sessão; senão a fábrica termina com
                        código 1 e a execução reprova;
                      - cada sessão enxerga só a própria pasta do canal (/sessao), um /tmp só dela e um /run vazio:
                        nenhuma pasta, FIFO ou socket de outra sessão; rede e IPC (sockets abstratos, filas SysV e POSIX)
                        são do namespace dela (N5).
                    Ao receber SIGTERM (fim da execução), encerra e confere todas as sessões e grava o resultado em
                    /run/rpc/estado-fabrica.
"""
import ctypes
import os
import platform
import select
import signal
import stat
import sys
import time

FALHA = 90
MS_RDONLY, MS_NOSUID, MS_NODEV, MS_NOEXEC = 1, 2, 4, 8
MS_REMOUNT, MS_BIND, MS_REC, MS_PRIVATE = 32, 4096, 16384, 1 << 18
MNT_DETACH = 2
PIVOT_ROOT = {"x86_64": 155, "aarch64": 41}
DISPOSITIVOS = ("null", "zero", "full", "random", "urandom")
# Pastas da raiz mínima em que a área escreve (tmpfs novos). Todo o resto precisa ser somente leitura.
GRAVAVEIS = ("/tmp", "/run")
ESPERA_SESSAO = 5.0
ESPERA_FABRICA = 20.0

libc = ctypes.CDLL(None, use_errno=True)
libc.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_char_p]
libc.umount2.argtypes = [ctypes.c_char_p, ctypes.c_int]
libc.syscall.restype = ctypes.c_long


class Falha(Exception):
    pass


def _b(x):
    return None if x is None else os.fsencode(x)


def montar(origem, destino, tipo=None, flags=0, dados=None):
    if libc.mount(_b(origem), _b(destino), _b(tipo), flags, _b(dados)) != 0:
        e = ctypes.get_errno()
        raise Falha(f"mount {destino}: {os.strerror(e)}")


def ligar_ro(origem, destino, extra=MS_NOSUID | MS_NODEV):
    """Bind somente leitura (o remount é que aplica o ro ao novo ponto de montagem)."""
    montar(origem, destino, None, MS_BIND)
    montar(None, destino, None, MS_REMOUNT | MS_BIND | MS_RDONLY | extra)


def tmpfs(destino, opcoes, flags=MS_NOSUID | MS_NODEV):
    montar("tmpfs", destino, "tmpfs", flags, opcoes)


def ocultar_chaves():
    """/proc/keys e /proc/key-users mostram chaves do mesmo UID criadas fora da área: ficam vazios (D1)."""
    for f in ("/proc/keys", "/proc/key-users"):
        if os.path.exists(f):
            montar("/dev/null", f, None, MS_BIND)


def montagens():
    """[(ponto de montagem, opções do ponto)] de /proc/self/mountinfo."""
    out = []
    for linha in open("/proc/self/mountinfo", encoding="utf-8", errors="replace"):
        campos = linha.split()
        mp = campos[4].encode().decode("unicode_escape")
        out.append((mp, campos[5].split(",")))
    return out


def especiais(raiz, pular=()):
    """Primeiro FIFO, socket ou dispositivo sob raiz (sem seguir links), ou None."""
    pilha = [raiz]
    while pilha:
        d = pilha.pop()
        try:
            it = os.scandir(d)
        except OSError as e:
            raise Falha(f"não foi possível ler {d}: {e.strerror}")
        with it:
            for e in it:
                st = e.stat(follow_symlinks=False)
                if stat.S_ISDIR(st.st_mode):
                    if e.path not in pular:
                        pilha.append(e.path)
                elif not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
                    return e.path
    return None


def links(raiz, pular):
    """Primeiro link simbólico sob raiz (fora das pastas puladas), ou None."""
    for base, dirs, arqs in os.walk(raiz):
        for x in dirs + arqs:
            p = os.path.join(base, x)
            if p in pular:
                continue
            if os.path.islink(p):
                return p
        dirs[:] = [d for d in dirs if os.path.join(base, d) not in pular and not os.path.islink(os.path.join(base, d))]
    return None


def raiz():
    m = os.environ["M"]
    repo, testes, entrada = os.environ["REPO"], os.environ.get("TESTES", ""), os.environ.get("ENTRADA", "")
    node, node_modules, py = os.environ["NODE_DIR"], os.environ.get("NODE_MODULES", ""), os.environ["PY_CAIXA"]
    if not py.startswith("/usr/"):
        raise Falha(f"o python da área ({py}) precisa estar em /usr (a raiz mínima só leva /usr e /etc do host)")
    r = os.path.join(m, "raiz")
    montar(None, "/", None, MS_REC | MS_PRIVATE)
    tmpfs(r, "size=16m,mode=0755")
    for d in ("usr", "etc", "dev", "proc", "tmp", "run", "repo", "node", "entrada", "ops", "sessao", ".antiga"):
        os.mkdir(os.path.join(r, d), 0o755)
    for nome in ("bin", "sbin", "lib", "lib32", "lib64", "libx32"):
        p = "/" + nome
        if os.path.islink(p):
            destino = os.readlink(p)
            if destino.lstrip("/").split("/", 1)[0] != "usr":
                raise Falha(f"/{nome} aponta para fora de /usr ({destino})")
            os.symlink(destino, os.path.join(r, nome))
        elif os.path.isdir(p):
            os.mkdir(os.path.join(r, nome), 0o755)
            ligar_ro(p, os.path.join(r, nome))
    ligar_ro("/usr", os.path.join(r, "usr"))
    ligar_ro("/etc", os.path.join(r, "etc"))
    ligar_ro(repo, os.path.join(r, "repo"))
    if testes:
        if not os.path.isdir(os.path.join(r, "repo", "tests")):
            raise Falha("o repositório não tem a pasta tests/ (ponto de montagem dos testes confiáveis)")
        ligar_ro(testes, os.path.join(r, "repo", "tests"))
    if node_modules:
        if not os.path.isdir(os.path.join(r, "repo", "node_modules")):
            raise Falha("o repositório não tem a pasta node_modules/ (ponto de montagem das dependências)")
        ligar_ro(node_modules, os.path.join(r, "repo", "node_modules"))
    if os.path.isdir(os.path.join(r, "repo", ".next")):
        tmpfs(os.path.join(r, "repo", ".next"), "size=4k,mode=0555", MS_NOSUID | MS_NODEV | MS_RDONLY)
    ligar_ro(node, os.path.join(r, "node"))
    if entrada:
        ligar_ro(entrada, os.path.join(r, "entrada"))
    ligar_ro(os.path.join(m, "ops"), os.path.join(r, "ops"))
    # /dev: só os dispositivos de dados (sem disco, sem terminal do host, sem /dev/shm gravável)
    dev = os.path.join(r, "dev")
    tmpfs(dev, "size=64k,mode=0755", MS_NOSUID | MS_NOEXEC)
    for n in DISPOSITIVOS:
        alvo = os.path.join(dev, n)
        open(alvo, "w").close()
        montar("/dev/" + n, alvo, None, MS_BIND)
        # somente leitura no ponto de montagem não impede ler/escrever no dispositivo (só nos dados do sistema de arquivos)
        montar(None, alvo, None, MS_REMOUNT | MS_BIND | MS_RDONLY | MS_NOSUID | MS_NOEXEC)
    for n, destino in (("fd", "/proc/self/fd"), ("stdin", "/proc/self/fd/0"), ("stdout", "/proc/self/fd/1"), ("stderr", "/proc/self/fd/2")):
        os.symlink(destino, os.path.join(dev, n))
    os.mkdir(os.path.join(dev, "shm"), 0o755)
    montar(None, dev, None, MS_REMOUNT | MS_RDONLY | MS_NOSUID | MS_NOEXEC)
    # troca a raiz
    os.chdir(r)
    if libc.syscall(ctypes.c_long(PIVOT_ROOT[platform.machine()]), b".", b".antiga") != 0:
        raise Falha(f"pivot_root: {os.strerror(ctypes.get_errno())}")
    os.chdir("/")
    montar("proc", "/proc", "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC, "hidepid=2")
    if libc.umount2(b"/.antiga", MNT_DETACH) != 0:
        raise Falha(f"desmontar a raiz antiga: {os.strerror(ctypes.get_errno())}")
    os.rmdir("/.antiga")
    ocultar_chaves()
    tmpfs("/tmp", "size=512m,mode=0755", MS_NOSUID | MS_NODEV)
    tmpfs("/run", "size=16m,mode=0755", MS_NOSUID | MS_NODEV | MS_NOEXEC)
    montar(None, "/", None, MS_REMOUNT | MS_RDONLY | MS_NOSUID | MS_NODEV)
    # conferências (falha fechada)
    for mp, op in montagens():
        if mp in GRAVAVEIS or mp == "/proc" or mp.startswith("/proc/"):
            continue
        if "ro" not in op:
            raise Falha(f"montagem gravável fora da lista permitida: {mp}")
    if {mp for mp, _ in montagens()} & {"/.antiga"} or os.path.exists("/opt") or os.path.exists("/home"):
        raise Falha("a raiz antiga continua visível")
    pular = {"/repo/node_modules", "/repo/.git", "/repo/.next"}
    achado = links("/repo", pular)
    if achado:
        raise Falha("link simbólico no repositório: " + os.path.relpath(achado, "/repo"))
    for base in ("/etc", "/repo", "/node", "/entrada", "/ops"):
        achado = especiais(base, pular={"/repo/.git"})
        if achado:
            raise Falha(f"FIFO, socket ou dispositivo na área (não permitido): {achado}")


# ------------------------------------------------------------------------------------------
# Sessões
# ------------------------------------------------------------------------------------------
def tarefas():
    """[(pid, tid, estado, uid real, namespace de processos)] de cada thread visível (não só do líder: N1)."""
    out = []
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            tids = os.listdir(f"/proc/{p}/task")
        except OSError:
            continue
        for t in tids:
            base = f"/proc/{p}/task/{t}"
            try:
                est, uid = "?", None
                for linha in open(base + "/status", encoding="utf-8", errors="replace"):
                    if linha.startswith("State:"):
                        est = linha.split()[1]
                    elif linha.startswith("Uid:"):
                        uid = int(linha.split()[1])
                try:
                    ns = os.readlink(base + "/ns/pid")
                except OSError:
                    ns = None
                out.append((int(p), int(t), est, uid, ns))
            except (OSError, ValueError):
                continue
    return out


def iniciar_sessao(nome, u):
    """PID 1 da sessão (root). Prepara montagem, rede e IPC próprios, abre o servidor do patch como o usuário da sessão
    e espera: quando o servidor termina, este processo sai e o kernel encerra o namespace inteiro."""
    os.unshare(os.CLONE_NEWNS | os.CLONE_NEWNET | os.CLONE_NEWIPC)
    montar(None, "/", None, MS_REC | MS_PRIVATE)
    ligar_ro(f"/run/rpc/sessoes/{nome}", "/sessao")
    montar("proc", "/proc", "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC, "hidepid=2")
    ocultar_chaves()
    tmpfs("/run", "size=4k,mode=0755", MS_NOSUID | MS_NODEV | MS_NOEXEC | MS_RDONLY)
    tmpfs("/tmp", "size=512m,mode=0711", MS_NOSUID | MS_NODEV)
    casa = f"/tmp/patch-{u}"
    os.mkdir(casa, 0o700)
    os.chown(casa, u, u)
    os.chdir("/repo")
    amb_caixa = ["PATH=/node/bin:/usr/local/bin:/usr/bin:/bin", f"HOME={casa}", f"TMPDIR={casa}", "LANG=C.UTF-8", "TZ=UTC",
                 *(["CI=true"] if os.environ.get("CI_CAIXA") else []), "NO_COLOR=1", "NODE_OPTIONS=" + os.environ["NODE_OPTIONS_CAIXA"],
                 "RPC_REPO=/repo"]
    cmd = ["setpriv", f"--reuid={u}", f"--regid={u}", "--clear-groups", "--no-new-privs", "--inh-caps=-all", "--bounding-set=-all", "--",
           "env", "-i", *amb_caixa,
           "prlimit", "--nproc=256", "--nofile=4096", "--core=0", "--fsize=268435456", "--",
           os.environ["PY_CAIXA"], "-I", "-B", "-X", "pycache_prefix=/dev/null/sem-bytecode", os.environ["SEM_CHAVEIRO"], "--",
           "node_modules/.bin/tsx", "--tsconfig", "tsconfig.json", os.environ["RPC_SERVIDOR"], "sessao", "/sessao", nome]
    nulo = os.open("/dev/null", os.O_RDWR)
    servidor = os.fork()
    if servidor == 0:
        for fd in (0, 1):   # stderr da sessão continua indo para o log da área (o host registra; não decide nada)
            os.dup2(nulo, fd)
        os.closerange(3, 65536)
        try:
            os.execvpe(cmd[0], cmd, {"PATH": "/usr/bin:/bin"})
        finally:
            os._exit(127)
    os.closerange(3, 65536)
    # recolhe todo processo órfão do namespace; sai quando o servidor sair (o kernel leva o resto)
    while True:
        try:
            pid, _ = os.wait()
        except ChildProcessError:
            os._exit(0)
        except InterruptedError:
            continue
        if pid == servidor:
            os._exit(0)


def encerrar(filho, nsfd, ns, u):
    """Encerra a sessão pelo kernel e confere. Devolve a lista de problemas (vazia = encerramento comprovado)."""
    problemas = []
    try:
        os.kill(filho, signal.SIGKILL)   # filho ainda não recolhido: o PID não pode ter sido reaproveitado
    except ProcessLookupError:
        pass
    fim = time.monotonic() + ESPERA_SESSAO
    recolhido = False
    while time.monotonic() < fim:
        pid, _ = os.waitpid(filho, os.WNOHANG)
        if pid:
            recolhido = True
            break
        time.sleep(0.01)
    if not recolhido:
        problemas.append(f"o PID 1 da sessão {u} não terminou em {ESPERA_SESSAO:.0f} s")
    # o namespace continua aberto (nsfd): o número dele não pode ter sido reaproveitado por outra sessão
    restos = [t for t in tarefas() if t[3] == u or (ns and t[4] == ns)]
    if restos:
        problemas.append(f"{len({t[0] for t in restos})} processo(s) da sessão {u} existiam depois do encerramento: "
                         + ", ".join(f"{t[0]}/{t[1]}:{t[2]}" for t in restos[:6]))
        for t in restos:
            try:
                os.kill(t[0], signal.SIGKILL)
            except OSError:
                pass
    if nsfd is not None:
        os.close(nsfd)
    return problemas


def supervisor(nome, u, req):
    termina = []
    signal.signal(signal.SIGTERM, lambda *_: termina.append(1))
    d = f"/run/rpc/sessoes/{nome}"
    try:
        pfd = os.pidfd_open(req)
    except OSError:
        pfd = None   # quem pediu já terminou: não abre sessão nenhuma
    problemas = []
    if pfd is not None:
        os.unshare(os.CLONE_NEWPID)
        filho = os.fork()
        if filho == 0:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            try:
                iniciar_sessao(nome, u)
            except BaseException as e:   # noqa: BLE001 — qualquer erro de preparação: a sessão não abre
                try:
                    os.write(2, f"area.py: sessão {u} não abriu: {e}\n".encode())
                finally:
                    os._exit(91)
        try:
            nsfd = os.open(f"/proc/{filho}/ns/pid", os.O_RDONLY)
            ns = os.readlink(f"/proc/{filho}/ns/pid")
        except OSError:
            nsfd, ns = None, None
        if ns == os.readlink("/proc/self/ns/pid"):
            # a sessão não ganhou namespace próprio: o encerramento não pode usar o namespace (seria o da área inteira)
            problemas.append(f"a sessão {u} não ganhou namespace de processos próprio")
            os.close(nsfd)
            nsfd, ns = None, None
        try:
            pfd_filho = os.pidfd_open(filho)
        except OSError:
            pfd_filho = None
        vigiar = [x for x in (pfd, pfd_filho) if x is not None]
        while not termina:
            try:
                prontos, _, _ = select.select(vigiar, [], [], 0.2)
            except InterruptedError:
                continue
            if prontos:
                break
        problemas += encerrar(filho, nsfd, ns, u)
    try:
        for x in ("c2s", "s2c"):
            if os.path.lexists(os.path.join(d, x)):
                os.unlink(os.path.join(d, x))
        if os.path.isdir(d):
            os.rmdir(d)
    except OSError as e:
        problemas.append(f"pasta da sessão {u} não removida: {e.strerror}")
    if problemas:
        try:
            with open(f"/run/rpc/encerramento-falhou-{u}", "w") as f:
                f.write("; ".join(problemas))
        finally:
            os._exit(1)
    os._exit(0)


def nova_sessao(nome, n):
    u = int(os.environ["UID_BASE"]) + n
    if u > int(os.environ["UID_MAX"]):
        return None
    iso = int(os.environ["UID_ISOLADO"])
    d = f"/run/rpc/novas/{nome}"
    os.mkdir(d, 0o700)
    os.mkfifo(os.path.join(d, "c2s"), 0o640)
    os.mkfifo(os.path.join(d, "s2c"), 0o420)
    for x in ("c2s", "s2c"):
        os.chown(os.path.join(d, x), iso, u)
    os.chmod(os.path.join(d, "c2s"), 0o640)
    os.chmod(os.path.join(d, "s2c"), 0o420)
    os.chmod(d, 0o711)
    if os.path.lexists(f"/run/rpc/sessoes/{nome}"):
        raise Falha("sessão repetida")
    os.rename(d, f"/run/rpc/sessoes/{nome}")
    return u


def fabrica():
    termina = []
    signal.signal(signal.SIGTERM, lambda *_: termina.append(1))
    supervisores, problemas, n, buf = {}, [], 0, b""
    fd = 8
    aberto = True
    while not termina:
        try:
            prontos, _, _ = select.select([fd] if aberto else [], [], [], 0.2)
        except InterruptedError:
            continue
        while supervisores:   # recolhe supervisores que já terminaram
            try:
                pid, st = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if not pid:
                break
            u = supervisores.pop(pid, None)
            if os.waitstatus_to_exitcode(st) != 0:
                problemas.append(f"sessão {u}: encerramento não confirmado")
        if not prontos:
            continue
        bloco = os.read(fd, 4096)
        if not bloco:
            aberto = False
            continue
        buf += bloco
        while b"\n" in buf:
            linha, buf = buf.split(b"\n", 1)
            partes = linha.decode("ascii", "replace").split(" ")
            if len(partes) != 2 or not partes[1].isdigit():
                continue
            nome, req = partes
            if not (nome.startswith("s-") and len(nome) == 34 and all(c in "0123456789abcdef" for c in nome[2:])):
                continue
            n += 1
            try:
                u = nova_sessao(nome, n)
            except (OSError, Falha):
                continue
            if u is None:
                continue
            pid = os.fork()
            if pid == 0:
                try:
                    os.close(fd)
                    supervisor(nome, u, int(req))
                finally:
                    os._exit(1)
            supervisores[pid] = u
    # fim da execução: encerra e confere todas as sessões
    for pid in list(supervisores):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    fim = time.monotonic() + ESPERA_FABRICA
    while supervisores and time.monotonic() < fim:
        try:
            pid, st = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if not pid:
            time.sleep(0.02)
            continue
        u = supervisores.pop(pid, None)
        if os.waitstatus_to_exitcode(st) != 0:
            problemas.append(f"sessão {u}: encerramento não confirmado")
    for pid, u in supervisores.items():
        problemas.append(f"sessão {u}: o supervisor não terminou")
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    for f in sorted(os.listdir("/run/rpc")):
        if f.startswith("encerramento-falhou-"):
            problemas.append(open(os.path.join("/run/rpc", f), encoding="utf-8", errors="replace").read()[:300])
    with open("/run/rpc/estado-fabrica", "w") as f:
        f.write("ok" if not problemas else "; ".join(problemas)[:2000])
    return 0 if not problemas else 1


def main():
    modo = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if modo == "raiz":
            raiz()
            return 0
        if modo == "fabrica":
            return fabrica()
    except (Falha, OSError, KeyError) as e:
        sys.stderr.write(f"{e}\n")
        return FALHA
    sys.stderr.write("uso: area.py raiz|fabrica\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
