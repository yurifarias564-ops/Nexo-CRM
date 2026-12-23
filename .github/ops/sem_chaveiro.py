#!/usr/bin/env python3
"""Inicia um comando com as chamadas de keyring do kernel bloqueadas por seccomp (auditoria 6 do PR #7, achado D1).

Os keyrings do kernel (add_key, request_key, keyctl) não ficam no sistema de arquivos e nenhum namespace usado pela
área isolada os separa: uma chave gravada por um UID numa execução era lida pelo mesmo UID na execução seguinte
(o keyring persistente dura 3 dias). Este lançador:

  1. liga no_new_privs (exigido pelo kernel para um filtro instalado por quem não é root);
  2. instala um filtro seccomp (BPF) que devolve EPERM para add_key, request_key e keyctl na arquitetura nativa
     (x86_64 ou aarch64); em x86_64 também nega toda a ABI x32 (bit 0x40000000); qualquer outra arquitetura de
     chamada (por exemplo i386 por int 0x80) mata o processo;
  3. confere o filtro: keyctl precisa responder EPERM; senão, sai com 98 sem executar nada;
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
JEQ_K = 0x15      # BPF_JMP | BPF_JEQ | BPF_K
JGE_K = 0x35      # BPF_JMP | BPF_JGE | BPF_K
RET_K = 0x06      # BPF_RET | BPF_K
# offsetof(struct seccomp_data, nr) = 0, arch = 4
ARQUITETURAS = {
    # máquina: (AUDIT_ARCH, (add_key, request_key, keyctl), nega x32)
    "x86_64": (0xC000003E, (248, 249, 250), True),
    "aarch64": (0xC00000B7, (217, 218, 219), False),
}
KEYCTL_GET_KEYRING_ID = 0
KEY_SPEC_USER_KEYRING = -4


def falhar(motivo):
    sys.stderr.write(f"SEM_CHAVEIRO_FALHOU: {motivo}\n")
    sys.stderr.flush()
    os._exit(FALHA)


def programa(arch, numeros, nega_x32):
    """Lista de instruções (code, jt, jf, k). Cada salto é relativo à instrução seguinte."""
    nega_chave = SECCOMP_RET_ERRNO | EPERM
    corpo = [(LD_W_ABS, 0, 0, 0)]                       # A = nr
    if nega_x32:
        corpo.append((JGE_K, 0, 1, 0x40000000))          # x32 → nega (próxima instrução)
        corpo.append((RET_K, 0, 0, nega_chave))
    for i, n in enumerate(numeros):
        corpo.append((JEQ_K, 0, 1, n))                   # keyring → nega
        corpo.append((RET_K, 0, 0, nega_chave))
    corpo.append((RET_K, 0, 0, SECCOMP_RET_ALLOW))
    return [(LD_W_ABS, 0, 0, 4),                         # A = arch
            (JEQ_K, 1, 0, arch),                         # arquitetura nativa → segue; outra → mata
            (RET_K, 0, 0, SECCOMP_RET_KILL_PROCESS)] + corpo


def instalar():
    maquina = platform.machine()
    if maquina not in ARQUITETURAS:
        falhar(f"arquitetura sem suporte: {maquina}")
    arch, numeros, x32 = ARQUITETURAS[maquina]
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        falhar(f"no_new_privs recusado (errno {ctypes.get_errno()})")
    instr = programa(arch, numeros, x32)
    filtro = b"".join(struct.pack("HBBI", *i) for i in instr)
    buf = ctypes.create_string_buffer(filtro, len(filtro))

    class Prog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]
    prog = Prog(len(instr), ctypes.cast(buf, ctypes.c_void_p))
    if libc.prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, ctypes.addressof(prog), 0, 0) != 0:
        falhar(f"filtro seccomp recusado pelo kernel (errno {ctypes.get_errno()})")
    # Conferência: o keyctl precisa ser negado com EPERM (o filtro está ativo e é o nosso)
    libc.syscall.restype = ctypes.c_long
    r = libc.syscall(ctypes.c_long(numeros[2]), ctypes.c_long(KEYCTL_GET_KEYRING_ID), ctypes.c_long(KEY_SPEC_USER_KEYRING), ctypes.c_long(0))
    if r != -1 or ctypes.get_errno() != EPERM:
        falhar(f"conferência do filtro não bateu (keyctl devolveu {r}, errno {ctypes.get_errno()})")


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
