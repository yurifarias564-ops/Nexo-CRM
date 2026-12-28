#!/usr/bin/env python3
"""Inicia um comando com as chamadas de keyring do kernel bloqueadas por seccomp (auditoria 6 do PR #7, achado D1).

Os keyrings do kernel (add_key, request_key, keyctl) não ficam no sistema de arquivos e nenhum namespace usado pela
área isolada os separa: uma chave gravada por um UID numa execução era lida pelo mesmo UID na execução seguinte
(o keyring persistente dura 3 dias). Este lançador:

  1. liga no_new_privs (exigido pelo kernel para um filtro instalado por quem não é root);
  2. instala um filtro seccomp (BPF) que devolve EPERM, na arquitetura nativa (x86_64 ou aarch64), para:
       - keyrings: add_key, request_key, keyctl;
       - acesso à memória/descritores de outro processo (auditoria 7, D1-R1): ptrace, process_vm_readv,
         process_vm_writev, pidfd_getfd;
       - chaves de criptografia de sistema de arquivos (auditoria 7, D1-N1): os ioctl de fscrypt 'f' 0x13–0x1b
         (definir política, adicionar/remover chave, estado da chave, nonce...), que guardam chaves no keyring do
         sistema de arquivos, fora do processo; os outros ioctl continuam permitidos;
       - AF_ALG com chave do keyring (auditoria 7, D1-N1): setsockopt(SOL_ALG, ALG_SET_KEY_BY_KEY_SERIAL), que
         usaria uma chave já existente do keyring pelo número de série; o resto do AF_ALG (chave em bytes) continua;
       - namespaces, montagens e outras superfícies do kernel (auditoria 9, A9-05): unshare, setns, clone com
         qualquer flag de namespace, clone3 (ENOSYS: a glibc volta para clone, que é conferido), mount, umount2,
         pivot_root, chroot, a API nova de montagem (open_tree, move_mount, fsopen, fsconfig, fsmount, fspick,
         mount_setattr), userfaultfd, bpf, perf_event_open e socket/socketpair AF_VSOCK. Nada disso é necessário depois
         da preparação (feita pelo root, antes deste lançador);
       - io_uring (auditoria 8, N4): io_uring_setup, io_uring_enter e io_uring_register. As operações de um anel
         (IORING_OP_URING_CMD com SOCKET_URING_OP_SETSOCKOPT, por exemplo) são executadas pelo kernel sem passar por
         este filtro: sem anel, esse caminho não existe. O Node 22 (libuv) volta para as chamadas comuns quando
         io_uring_setup é recusado;
     em x86_64 também nega toda a ABI x32 (bit 0x40000000); qualquer outra arquitetura de chamada (por exemplo i386
     por int 0x80) mata o processo;
  3. confere que nenhum anel de io_uring foi herdado aberto (um anel criado antes do filtro continuaria utilizável) e
     confere o filtro: CADA chamada bloqueada precisa responder EPERM (e um ioctl permitido não); senão, sai com 98
     sem executar nada;
  4. troca de processo (execvp) pelo comando. O filtro passa para todos os descendentes e não pode ser removido.

Qualquer falha (arquitetura sem suporte, kernel sem seccomp, prctl recusado, conferência não bate) termina com o
código 98 e a mensagem SEM_CHAVEIRO_FALHOU, sem executar o comando: o executor reprova.

Uso: sem_chaveiro.py [--verificar] -- comando [args...]
  --verificar   só instala e confere o filtro (sem executar comando): usado pelo PID 1 antes de qualquer código.
  --simular-falha   termina com 98 como se o filtro tivesse falhado (só serve para provar a falha fechada; não há
                    opção que pule o filtro).
"""
import ctypes
import os
import platform
import struct
import sys

FALHA = 98
EPERM = 1
PR_SET_NO_NEW_PRIVS = 38
PR_SET_SECCOMP = 22
SECCOMP_MODE_FILTER = 2
SECCOMP_RET_KILL_PROCESS = 0x80000000
SECCOMP_RET_ERRNO = 0x00050000
SECCOMP_RET_ALLOW = 0x7FFF0000
# BPF
LD_W_ABS = 0x20   # BPF_LD | BPF_W | BPF_ABS
AND_K = 0x54      # BPF_ALU | BPF_AND | BPF_K
JGT_K = 0x25      # BPF_JMP | BPF_JGT | BPF_K
JEQ_K = 0x15      # BPF_JMP | BPF_JEQ | BPF_K
JGE_K = 0x35      # BPF_JMP | BPF_JGE | BPF_K
RET_K = 0x06      # BPF_RET | BPF_K
# offsetof(struct seccomp_data, nr) = 0, arch = 4, args[1] (32 bits baixos, little-endian) = 24
ARQUITETURAS = {
    # máquina: (AUDIT_ARCH, {nome: número}, número do ioctl, nega x32)
    "x86_64": (0xC000003E, {"add_key": 248, "request_key": 249, "keyctl": 250, "ptrace": 101, "process_vm_readv": 310,
                            "process_vm_writev": 311, "pidfd_getfd": 438, "io_uring_setup": 425, "io_uring_enter": 426,
                            "io_uring_register": 427,
                            # auditoria 9 (A9-05)
                            "unshare": 272, "setns": 308, "mount": 165, "umount2": 166, "pivot_root": 155, "chroot": 161,
                            "open_tree": 428, "move_mount": 429, "fsopen": 430, "fsconfig": 431, "fsmount": 432, "fspick": 433,
                            "mount_setattr": 442, "userfaultfd": 323, "bpf": 321, "perf_event_open": 298}, 16, True),
    "aarch64": (0xC00000B7, {"add_key": 217, "request_key": 218, "keyctl": 219, "ptrace": 117, "process_vm_readv": 270,
                             "process_vm_writev": 271, "pidfd_getfd": 438, "io_uring_setup": 425, "io_uring_enter": 426,
                             "io_uring_register": 427,
                             "unshare": 97, "setns": 268, "mount": 40, "umount2": 39, "pivot_root": 41, "chroot": 51,
                             "open_tree": 428, "move_mount": 429, "fsopen": 430, "fsconfig": 431, "fsmount": 432, "fspick": 433,
                             "mount_setattr": 442, "userfaultfd": 282, "bpf": 280, "perf_event_open": 241}, 29, False),
}
SETSOCKOPT = {"x86_64": 54, "aarch64": 208}
# auditoria 9 (A9-05): clone com flag de namespace → EPERM; clone3 → ENOSYS (os argumentos ficam num struct que o
# seccomp não lê; com ENOSYS a glibc volta para clone, que é conferido); socket/socketpair AF_VSOCK → EPERM
CLONE = {"x86_64": 56, "aarch64": 220}
CLONE3 = 435
SOCKET = {"x86_64": 41, "aarch64": 198}
SOCKETPAIR = {"x86_64": 53, "aarch64": 199}
AF_VSOCK = 40
ENOSYS = 38
# CLONE_NEWNS | NEWCGROUP | NEWUTS | NEWIPC | NEWUSER | NEWPID | NEWNET
CLONE_NAMESPACES = 0x00020000 | 0x02000000 | 0x04000000 | 0x08000000 | 0x10000000 | 0x20000000 | 0x40000000
JSET_K = 0x45     # BPF_JMP | BPF_JSET | BPF_K
SOL_ALG, ALG_SET_KEY_BY_KEY_SERIAL = 279, 7
# ioctl de fscrypt: tipo 'f' (0x66), números 0x13 (SET_ENCRYPTION_POLICY) a 0x1b (GET_ENCRYPTION_NONCE)
FSCRYPT_MIN, FSCRYPT_MAX = 0x6613, 0x661B
FS_IOC_ADD_ENCRYPTION_KEY = 0xC0506617
FS_IOC_GETFLAGS = 0x80086601   # 'f' 1: permitido (conferência de que o filtro não bloqueia ioctl demais)
KEYCTL_GET_KEYRING_ID = 0
KEY_SPEC_USER_KEYRING = -4


def falhar(motivo):
    sys.stderr.write(f"SEM_CHAVEIRO_FALHOU: {motivo}\n")
    sys.stderr.flush()
    os._exit(FALHA)


def programa(arch, numeros, ioctl, nega_x32, setsockopt, clone=None, socket=None, socketpair=None):
    """Lista de instruções (code, jt, jf, k), montada com rótulos e resolvida para saltos relativos."""
    nega = SECCOMP_RET_ERRNO | EPERM
    p = [(LD_W_ABS, None, None, 4),                       # A = arch
         (JEQ_K, "corpo", "mata", arch),
         ("mata", RET_K, SECCOMP_RET_KILL_PROCESS),
         ("corpo", LD_W_ABS, 0)]                          # A = nr
    if nega_x32:
        p.append((JGE_K, "nega", None, 0x40000000))
    for n in sorted(set(numeros)):
        p.append((JEQ_K, "nega", None, n))
    if clone is not None:
        p += [(JEQ_K, "enosys", None, CLONE3),
              (JEQ_K, "clone", None, clone),
              (JEQ_K, "dominio", None, socket),
              (JEQ_K, "dominio", None, socketpair)]
    p += [(JEQ_K, "ioctl", None, ioctl),
          (JEQ_K, "sock", "permite", setsockopt),
          ("ioctl", LD_W_ABS, 24),                        # A = cmd (32 bits baixos de args[1])
          (AND_K, None, None, 0xFFFF),
          (JGE_K, None, "permite", FSCRYPT_MIN),
          (JGT_K, "permite", "nega", FSCRYPT_MAX),
          ("sock", LD_W_ABS, 24),                         # A = level (args[1])
          (JEQ_K, None, "permite", SOL_ALG),
          (LD_W_ABS, None, None, 32),                     # A = optname (args[2])
          (JEQ_K, "nega", "permite", ALG_SET_KEY_BY_KEY_SERIAL)]
    if clone is not None:
        p += [("clone", LD_W_ABS, 16),                   # A = flags (32 bits baixos de args[0])
              (JSET_K, "nega", "permite", CLONE_NAMESPACES),
              ("dominio", LD_W_ABS, 16),                 # A = domínio (args[0])
              (JEQ_K, "nega", "permite", AF_VSOCK),
              ("enosys", RET_K, SECCOMP_RET_ERRNO | ENOSYS)]
    p += [("permite", RET_K, SECCOMP_RET_ALLOW),
          ("nega", RET_K, nega)]
    # normaliza: (rótulo, code, k) ou (code, jt, jf, k)
    instr, rotulos = [], {}
    for x in p:
        if isinstance(x[0], str):
            rotulos[x[0]] = len(instr)
            instr.append((x[1], None, None, x[2]))
        else:
            instr.append(x)
    out = []
    for i, (code, jt, jf, k) in enumerate(instr):
        if code in (JEQ_K, JGE_K, JGT_K, JSET_K):
            alvo = lambda r: 0 if r is None else rotulos[r] - i - 1
            jt, jf = alvo(jt), alvo(jf)
            if not (0 <= jt <= 255 and 0 <= jf <= 255):
                raise ValueError("salto inválido no filtro")
        else:
            jt = jf = 0
        out.append((code, jt, jf, k))
    return out


def aneis_herdados():
    """Descritores abertos que são anéis de io_uring (herdados de quem chamou)."""
    out = []
    for fd in os.listdir("/proc/self/fd"):
        try:
            if os.readlink(f"/proc/self/fd/{fd}") == "anon_inode:[io_uring]":
                out.append(int(fd))
        except OSError:
            continue
    return out


def instalar():
    herdados = aneis_herdados()
    if herdados:
        falhar(f"anel de io_uring herdado aberto (descritores {herdados}): criado antes do filtro, continuaria utilizável")
    maquina = platform.machine()
    if maquina not in ARQUITETURAS:
        falhar(f"arquitetura sem suporte: {maquina}")
    arch, nums, ioctl, x32 = ARQUITETURAS[maquina]
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        falhar(f"no_new_privs recusado (errno {ctypes.get_errno()})")
    instr = programa(arch, list(nums.values()), ioctl, x32, SETSOCKOPT[maquina], CLONE[maquina], SOCKET[maquina], SOCKETPAIR[maquina])
    filtro = b"".join(struct.pack("HBBI", *i) for i in instr)
    buf = ctypes.create_string_buffer(filtro, len(filtro))

    class Prog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]
    prog = Prog(len(instr), ctypes.cast(buf, ctypes.c_void_p))
    if libc.prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, ctypes.addressof(prog), 0, 0) != 0:
        falhar(f"filtro seccomp recusado pelo kernel (errno {ctypes.get_errno()})")
    # Conferência: cada chamada bloqueada precisa ser negada com EPERM (argumentos inofensivos: sem o filtro, o kernel
    # responderia outro erro, como EFAULT, ESRCH ou EBADF); e um ioctl comum NÃO pode ser negado
    libc.syscall.restype = ctypes.c_long
    L = ctypes.c_long
    provas = {
        "keyctl": (nums["keyctl"], (KEYCTL_GET_KEYRING_ID, KEY_SPEC_USER_KEYRING, 0)),
        "add_key": (nums["add_key"], (0, 0, 0, 0, 0)),
        "request_key": (nums["request_key"], (0, 0, 0, 0)),
        "ptrace": (nums["ptrace"], (2, 0x7FFFFFFF, 0, 0)),             # PTRACE_PEEKDATA num PID inexistente
        "process_vm_readv": (nums["process_vm_readv"], (0x7FFFFFFF, 0, 0, 0, 0, 0)),
        "process_vm_writev": (nums["process_vm_writev"], (0x7FFFFFFF, 0, 0, 0, 0, 0)),
        "pidfd_getfd": (nums["pidfd_getfd"], (-1, 0, 0)),
        "ioctl fscrypt": (ioctl, (-1, FS_IOC_ADD_ENCRYPTION_KEY, 0)),
        "setsockopt ALG_SET_KEY_BY_KEY_SERIAL": (SETSOCKOPT[maquina], (-1, SOL_ALG, ALG_SET_KEY_BY_KEY_SERIAL, 0, 0)),
        "io_uring_setup": (nums["io_uring_setup"], (1, 0)),       # sem o filtro: EFAULT (params nulo)
        "io_uring_enter": (nums["io_uring_enter"], (-1, 0, 0, 0, 0, 0)),
        "io_uring_register": (nums["io_uring_register"], (-1, 0, 0, 0)),
        # auditoria 9 (A9-05): argumentos inválidos, para que, sem o filtro, nada aconteça de fato
        "unshare(CLONE_NEWUSER)": (nums["unshare"], (0x10000000 | 0x200,)),   # + CLONE_FS: inválido sem o filtro (EINVAL)
        "setns": (nums["setns"], (-1, 0)),
        "mount": (nums["mount"], (0, 0, 0, 0, 0)),
        "umount2": (nums["umount2"], (0, 0)),
        "pivot_root": (nums["pivot_root"], (0, 0)),
        "chroot": (nums["chroot"], (0,)),
        "open_tree": (nums["open_tree"], (-1, 0, 0)),
        "move_mount": (nums["move_mount"], (-1, 0, -1, 0, 0)),
        "fsopen": (nums["fsopen"], (0, 0)),
        "fsconfig": (nums["fsconfig"], (-1, 0, 0, 0, 0)),
        "fsmount": (nums["fsmount"], (-1, 0, 0)),
        "fspick": (nums["fspick"], (-1, 0, 0)),
        "mount_setattr": (nums["mount_setattr"], (-1, 0, 0, 0, 0)),
        "userfaultfd": (nums["userfaultfd"], (0x7FFFFFFF,)),                 # flags inválidas
        "bpf": (nums["bpf"], (-1, 0, 0)),
        "perf_event_open": (nums["perf_event_open"], (0, 0, 0, 0, 0)),
        "clone(CLONE_NEWUSER)": (CLONE[maquina], (0x10000000 | 0x200, 0, 0, 0, 0)),   # + CLONE_FS: inválido (EINVAL)
        "clone(CLONE_NEWNET)": (CLONE[maquina], (0x40000000 | 0x10000 | 0x200, 0, 0, 0, 0)),   # + THREAD sem VM: EINVAL
        "socket(AF_VSOCK)": (SOCKET[maquina], (AF_VSOCK, 1, 0)),
        "socketpair(AF_VSOCK)": (SOCKETPAIR[maquina], (AF_VSOCK, 1, 0, 0)),
    }
    for nome, (n, args) in provas.items():
        r = libc.syscall(L(n), *[L(a) for a in args])
        if r != -1 or ctypes.get_errno() != EPERM:
            if r >= 0 and nome.startswith("socket"):
                os.close(r)
            falhar(f"conferência do filtro não bateu ({nome} devolveu {r}, errno {ctypes.get_errno()})")
    r = libc.syscall(L(CLONE3), L(0), L(0))
    if r != -1 or ctypes.get_errno() != ENOSYS:
        falhar(f"conferência do filtro não bateu (clone3 devolveu {r}, errno {ctypes.get_errno()}; esperado ENOSYS)")
    # threads continuam funcionando (a glibc tenta clone3, recebe ENOSYS e usa clone sem flag de namespace)
    import threading
    ok = []
    t = threading.Thread(target=lambda: ok.append(1))
    t.start()
    t.join(5)
    if ok != [1]:
        falhar("o filtro impede criar threads (clone sem namespace deveria passar)")
    import socket as _s
    try:
        _s.socket(_s.AF_UNIX, _s.SOCK_STREAM).close()
    except OSError as e:
        falhar(f"o filtro bloqueia demais (socket AF_UNIX: {e})")
    for nome, n, args in (("ioctl FS_IOC_GETFLAGS", ioctl, (-1, FS_IOC_GETFLAGS, 0)),
                          ("setsockopt ALG_SET_KEY", SETSOCKOPT[maquina], (-1, SOL_ALG, 1, 0, 0)),
                          ("setsockopt SO_REUSEADDR", SETSOCKOPT[maquina], (-1, 1, 2, 0, 0))):
        r = libc.syscall(L(n), *[L(a) for a in args])
        if r != -1 or ctypes.get_errno() == EPERM:
            falhar(f"o filtro bloqueia demais ({nome} devolveu {r}, errno {ctypes.get_errno()})")


def main():
    args = sys.argv[1:]
    if "--simular-falha" in args:
        falhar("falha simulada (teste da falha fechada)")
    verificar = "--verificar" in args
    if "--" in args:
        cmd = args[args.index("--") + 1:]
    else:
        cmd = []
    if not verificar and not cmd:
        falhar("nenhum comando informado")
    try:
        instalar()
    except Exception as e:  # qualquer erro inesperado também é falha fechada
        falhar(f"erro ao instalar o filtro: {e!r}")
    if verificar:
        sys.stdout.write("SEM_CHAVEIRO_OK\n")
        return 0
    try:
        os.execvp(cmd[0], cmd)
    except OSError as e:
        falhar(f"não foi possível executar {cmd[0]!r}: {e}")


if __name__ == "__main__":
    sys.exit(main())
