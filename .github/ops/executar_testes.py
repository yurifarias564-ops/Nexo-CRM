#!/usr/bin/env python3
"""Executor confiável dos testes. Roda sempre a versão da main (área de autoproteção).

Arquitetura (PR #7, depois da auditoria independente):

  host (confiável)                         área isolada (código do patch roda aqui)
  ─────────────────                        ─────────────────────────────────────────
  1. confere a área de confiança           namespaces novos de processos, montagem, rede,
  2. extrai os testes confiáveis da main   IPC e hostname (unshare); sem rede nenhuma;
     (somente leitura, hash registrado)    usuário sem privilégio (nobody, setpriv sem
  3. autoteste do executor                 capacidades, no_new_privs); repositório e testes
  4. A: guardiões TypeScript ──────────▶   SOMENTE LEITURA, numa raiz mínima (pivot_root): nada
  5. A: testes confiáveis da main contra   do host além de /usr e /etc (somem GITHUB_ENV,
     o código do patch ────────────────▶   GITHUB_PATH, socket do Docker, credenciais do
  6. banco e migrations ───────────────▶   runner); ambiente vazio (env -i); limites de
  7. B: testes novos do patch ─────────▶   processos e arquivos; tempo máximo.
  8. C: confere cada execução (código de   Quando o processo principal termina, o PID 1 da
     saída pelo canal confiável, quem      área conta quem sobrou (reprova se houver), mata
     sobrou, namespace encerrado, TAP      todos e só então devolve o resultado. Quando o
     estrito, contagem, hashes)            PID 1 sai, o kernel encerra o namespace inteiro:
  9. resultado final único                 nenhum descendente escapa.

Por que não confiar no código de saída do node:test nem no TAP sozinho: a auditoria mostrou
que process.exit(0), um neto que segura a saída e reescreve o relatório, ou um teste que
reescreve outro arquivo de teste fazem uma suíte falhada parecer aprovada (E1c, E3, T3).

Uso:
  executar_testes.py guardioes <saida.json> <suite>...           (guardiões Python no host)
  executar_testes.py isolado <saida.json> --confiavel-sha SHA [--origem agente|pessoa]
                     [--conferir-main REMOTO] [--sem-autoteste]   (camadas A, B e C; exige root)
  (--confiavel-dir DIR só fora da CI, para desenvolvimento: não vale como prova)

Camada A pelo canal (.github/ops/rpc, depois da segunda auditoria): os testes confiáveis da main
rodam num processo (uid 65534) que NUNCA carrega código de src/; o código do patch roda em outro
processo e outro usuário e só troca dados com ele. O código do patch não alcança
node:assert, node:test, a contagem nem o relatório. A referência confiável é sempre um commit da
main (--confiavel-sha), conferido contra o manifesto do git e, na CI, contra a main remota.

Depois da quarta auditoria:
  - links simbólicos no repositório reprovam (no host e de novo pelo PID 1, já com a montagem somente
    leitura), e o processo confiável só carrega de uma lista permitida (rpc/cliente.cjs);
  - quem abre as sessões do patch é o PID 1 (root): um usuário, FIFOs e pasta temporária por sessão;
  - camada A isolada: quando o patch muda mais de um arquivo carregável, os testes confiáveis rodam de novo
    uma vez por arquivo, sobre a main com SÓ aquele arquivo do patch. Um arquivo não mascara a regressão de
    outro, porque o outro não está presente.

Depois da quinta auditoria:
  - lista permitida de escrita: toda montagem herdada do host fica somente leitura na área isolada (sem depender de
    nomes de pastas); só os tmpfs criados pelo PID 1 aceitam escrita, e neles só a pasta de cada usuário;
  - a 5b nunca aprova sozinha: agente reprovado; PR de pessoa BLOQUEADO (código 3) até liberação explícita do dono
    (liberar_integridade.py); "CI" não é definido dentro da área.

Depois da sexta auditoria:
  - keyrings do kernel: todo processo da área começa por sem_chaveiro.py (seccomp nega add_key/request_key/keyctl);
    o PID 1 confere o filtro antes de tudo e não monta a área se ele falhar; /proc/keys fica vazio;
  - o resumo da evidência da 5b é o hash de uma estrutura canônica (sem PIDs, horários ou pastas temporárias).

Depois da sétima auditoria:
  - o encerramento das sessões roda como root, processo a processo: nenhum processo com UID de sessão fica fora do
    filtro; o filtro também nega ptrace, process_vm_readv/writev, pidfd_getfd, os ioctl de fscrypt e
    ALG_SET_KEY_BY_KEY_SERIAL;
  - o disco precisa ser exatamente o commit testado (estágio 1, de novo no fim) e a evidência da 5b traz commit,
    árvore, referência e o hash do conteúdo efetivamente testado.

Depois da oitava auditoria (area.py):
  - cada sessão da camada A roda num namespace PRÓPRIO de processos, montagem, rede e IPC; o PID 1 dela é root (area.py)
    e, quando ela termina, o kernel encerra todos os processos e threads do namespace (inclusive o processo cuja thread
    principal saiu e outra continua, N1); o encerramento é conferido (PID 1 recolhido, nenhuma tarefa restante no
    namespace nem com o UID da sessão) e, se não for comprovado, a execução reprova. A contagem final olha thread a thread;
  - raiz mínima (pivot_root): a área só vê /usr e /etc somente leitura, o repositório, o node, os lançadores e alguns
    dispositivos; nada de /opt, /var, /home, sockets ou FIFOs do host (N6); FIFO, socket ou dispositivo no que ela monta
    reprova;
  - a área executa uma cópia imutável do commit testado (objetos do git conferidos pelo hash), de node_modules e do node,
    num tmpfs do namespace de montagem privado do executor; processos que etapas anteriores do job deixaram rodando são
    encerrados antes (N2);
  - io_uring negado pelo seccomp; anel herdado aberto impede o lançamento (N4).

Depois da nona auditoria:
  - identidade do objeto testado conferida pelos objetos do git (--esperado-pr, --esperado-commit, --esperado-patch);
    na CI, obrigatória (A9-01, A9-04);
  - node do tarball oficial conferido e node_modules reinstalado do lockfile da cópia, sem scripts e sem rede (A9-04);
  - executor e liberação isolados (-I -B, sem ler .pyc);
  - seccomp também nega namespaces, montagens, userfaultfd, bpf, perf e AF_VSOCK (A9-05);
  - limpeza do tmpfs privado no sucesso, na falha e na interrupção (A9-08).

Depois da décima auditoria:
  - guardiões da Central no estado-base (--base-commit: snapshot do commit-base pelos objetos conferidos) (A10-03);
  - todo Python filho com -I -B -X pycache_prefix e sem PYTHON*; scripts confiáveis se protegem ao iniciar (A10-04);
  - áreas isoladas registradas, encerradas e conferidas em sinal, exceção ou morte do executor (A10-05).

Limites (docs/seguranca/protecao-estrutural.md): testes não provam o comportamento em produção (o
código pode agir diferente quando percebe que está sob teste); os testes novos do patch (camada B)
rodam no mesmo processo do código do patch e valem só como alegação dele.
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
import glob
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
# Auditoria 9 (A9-04): bytecode e caminhos de importação. O executor roda como root: um .pyc em .github/ops/__pycache__
# (com o mesmo tamanho e data do fonte) ou um PYTHONPATH substituiriam o código validado. Ele se reexecuta isolado (-I:
# sem variáveis PYTHON*, sem site do usuário, sem o diretório atual no caminho) e sem gravar bytecode (-B), e o cache
# de bytecode aponta para um caminho que não pode existir: nenhum __pycache__ ao lado do código é lido.
ROOT = os.path.dirname(os.path.dirname(AQUI))
sys.path.append(AQUI)  # A10-04: depois da biblioteca padrão (um json.py plantado aqui não a substitui)
import politica  # noqa: E402
import area  # noqa: E402

for _m in (politica, area):
    if os.path.dirname(os.path.abspath(_m.__file__)) != AQUI or not _m.__file__.endswith(".py"):
        raise SystemExit(f"módulo {_m.__name__} carregado de fora do executor ou de bytecode: {_m.__file__}")

# ------------------------------------------------------------------------------------------
# Auditoria 12 (A12-05): PATH confiável quando o executor roda como root
# ------------------------------------------------------------------------------------------
# Antes, o workflow chamava "sudo -E env PATH=$PATH python3": um python3, git, unshare ou node plantado numa pasta
# gravável pelo runner (o tool cache do node, por exemplo) rodaria como root. Agora o workflow chama o interpretador
# absoluto com o ambiente zerado, e aqui, como root, o PATH só mantém pastas do root que ninguém mais grava (cada pasta
# acima delas também); toda ferramenta usada como root é conferida assim antes de qualquer etapa (0a).
PATH_SEGURO = ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin")
FERRAMENTAS_ROOT = ("git", "unshare", "setpriv", "prlimit", "mount", "bash", "tar")


def caminho_confiavel(p):
    """None se `p` (pelo caminho real) e cada pasta acima dele são do root e não graváveis por grupo ou outros;
    senão o motivo."""
    try:
        atual = os.path.realpath(p)
        while True:
            st = os.stat(atual)
            if st.st_uid != 0:
                return f"{atual} não é do root (uid {st.st_uid})"
            if st.st_mode & 0o022:
                return f"{atual} é gravável por grupo ou outros ({oct(st.st_mode & 0o777)})"
            if atual == "/":
                return None
            atual = os.path.dirname(atual)
    except OSError as e:
        return f"{p}: {e.strerror}"


def path_confiavel(extra=()):
    """PATH só com pastas confiáveis: as `extra` que passarem na conferência (na ordem dada) e depois as de PATH_SEGURO.
    Toda pasta que fica é do root e sem escrita de grupo/outros, então a ordem entre elas não abre substituição."""
    return ":".join(dict.fromkeys(d for d in (*extra, *PATH_SEGURO) if d and os.path.isabs(d) and os.path.isdir(d) and caminho_confiavel(d) is None))


def ferramentas_do_host():
    """A12-05: o interpretador e cada ferramenta que o executor usa como root vêm de caminho confiável. Problemas."""
    problemas = []
    if caminho_confiavel(sys.executable):
        problemas.append(f"interpretador {sys.executable}: {caminho_confiavel(sys.executable)}")
    for b in FERRAMENTAS_ROOT:
        w = shutil.which(b)
        if not w:
            problemas.append(f"ferramenta ausente no PATH confiável: {b}")
        elif caminho_confiavel(w):
            problemas.append(f"{b} ({w}): {caminho_confiavel(w)}")
    return problemas


def fixar_path_confiavel():
    """A12-05: como root, o PATH do executor fica só com pastas confiáveis. Chamado no início do main() (o executor);
    não ao importar o módulo, para não mudar o PATH de quem só usa funções dele (o liberador, os testes)."""
    if os.geteuid() == 0:
        os.environ["PATH"] = path_confiavel([d for d in os.environ.get("PATH", "").split(":")])

TIMEOUT = 1500
UID_ISOLADO = 65534   # processo confiável dos testes (node:test, node:assert, relatório)
UID_PATCH_BASE = 62000   # sessões do patch na camada A: a sessão n roda como UID_PATCH_BASE + n, só dela
UID_PATCH_MAX = 62400
MAX_ISOLADOS = 30     # arquivos do patch com execução isolada (o validador do agente limita o patch a 30)
# Arquivos de código do patch: cada um ganha a própria execução isolada, na qual NENHUM outro arquivo do patch existe
CARREGAVEL = re.compile(r"\.(ts|tsx|js|jsx|mjs|cjs|mts|cts|json|node)$")
RPC_CLIENTE = os.path.join(AQUI, "rpc", "cliente.cjs")
SEM_CHAVEIRO = os.path.join(AQUI, "sem_chaveiro.py")
AREA = os.path.join(AQUI, "area.py")
# Onde ficam as pastas temporárias do root (área, cópias). Em modo_isolado vira um tmpfs no namespace de montagem
# PRIVADO do executor (auditoria 8, N2): nenhum processo do host enxerga, nem um processo do runner que sobrou.
# Fora dele (autoteste, funções chamadas diretamente) é uma pasta de trabalho própria do processo em /run (A13-02,
# 14ª etapa): antes era /opt, que no runner hospedado é 0777 sem sticky (qualquer usuário renomearia ou trocaria as
# pastas onde o root põe fixtures, cópias e lançadores que depois executa). Use sempre base_temp().
BASE_TEMP = None
_TRABALHO = []
# Python do sistema que roda o lançador dentro da área (precisa estar fora das pastas escondidas; senão o PID 1 reprova)
PY_CAIXA = os.path.realpath(sys.executable)   # A12-05: o mesmo interpretador conferido, nunca o primeiro python3 do PATH
# Gerados pelo typecheck/build e pelo python do host, NÃO rastreados pelo git: os únicos arquivos fora do commit que a
# conferência do disco ignora. Auditoria 8 (N3): só nos lugares onde são gerados (raiz do repositório; __pycache__ só
# nas pastas do python confiável) e só se não estiverem no commit; nada disso entra na área (ela roda a cópia do commit).
GERADOS = re.compile(r"next-env\.d\.ts|[^/]+\.tsbuildinfo|(?:\.github/ops|tests/seguranca)/__pycache__/[^/]+\.pyc")
# /run por último: o próprio mount grava estado em /run/mount ao montar os anteriores
OCULTOS = ["/home", "/root", "/tmp", "/var/tmp", "/dev/shm", "/mnt", "/media", "/srv", "/var/lib/docker", "/var/lib/containerd", "/etc/sudoers.d", "/run"]
# Variáveis que existem dentro da área isolada (as do executor + as que o node:test e o tsx criam)
AMBIENTE_PERMITIDO = {"PATH", "HOME", "TMPDIR", "LANG", "TZ", "CI", "NO_COLOR", "NODE_OPTIONS", "PYTHONDONTWRITEBYTECODE", "GIT_CONFIG_COUNT",
                      "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "PARIDADE_JSON", "NODE_TEST_CONTEXT", "TSX_TSCONFIG_PATH", "RPC_DIR", "RPC_SRC", "RPC_UID_BASE", "RPC_UID_MAX"}
NODE_OPTIONS = "--conditions=react-server --max-old-space-size=3072"

# Suítes do host (só código confiável: não importam nem executam código do patch)
# A10-04: todo Python filho do executor começa isolado, sem bytecode e sem ler __pycache__ (o próprio script também se
# protege ao iniciar; aqui não há janela antes disso).
PY_FILHO = [sys.executable, "-I", "-B", "-X", "pycache_prefix=" + _SEM_BYTECODE]
SUITES_HOST = {
    "politica_test.py": [*PY_FILHO, "tests/seguranca/politica_test.py"],
    # 27ª etapa (tempo da CI): as três partes de politica_test.py (PARTES), uma por job do ci.yml; juntas executam o
    # mesmo que "politica_test.py" (que segue sendo a suíte inteira, usada pelo ops-autofix)
    "politica_test.py:base": [*PY_FILHO, "tests/seguranca/politica_test.py", "base"],
    "politica_test.py:nivel1": [*PY_FILHO, "tests/seguranca/politica_test.py", "nivel1"],
    "politica_test.py:a14": [*PY_FILHO, "tests/seguranca/politica_test.py", "a14"],
    "validate_patch_test.py": [*PY_FILHO, "tests/seguranca/validate_patch_test.py"],
    "workflow_policy_test.py": [*PY_FILHO, "tests/seguranca/workflow_policy_test.py"],
    "publicar_test.py": [*PY_FILHO, "tests/seguranca/publicar_test.py"],
    "migration_ops_test.mjs": ["node", "tests/seguranca/migration_ops_test.mjs"],
}

# Nunca legítimo num teste (o validador é mais amplo e eleva para nível 3)
PROIBIDO_EM_TESTE = [
    ("encerra ou altera o processo", r"process\s*\.\s*(exit|exitCode|abort|kill|reallyExit)\b|process\s*\[\s*[\"'`](exit|exitCode|abort|kill|reallyExit)"),
    ("pula, deixa pendente ou isola testes (skip/todo/only)", r"\.\s*(skip|todo|only)\s*\(|\b(skip|todo|only)\s*:"),
    ("mexe no reporter, no executor ou no cache de módulos", r"node:test/reporters|\brun\s*\(\s*\{|require\s*\.\s*cache|Module\s*\.\s*_|--test"),
]
DECLARACAO = re.compile(r"(?:^|[^\w.$])(?:test|it)(?:\s*\.\s*(?:only|skip|todo))?\s*\(", re.ASCII)
RESUMO_CAMPOS = ["tests", "suites", "pass", "fail", "cancelled", "skipped", "todo", "duration_ms"]
LINHA_TOPO = re.compile(r"^(not ok|ok) (\d+) - (.*?)(?: # (SKIP|TODO)\b.*)?$")
RESUMO_TEXTO = re.compile(r"(\d+) passaram, (\d+) falharam\s*$")

# PID 1 da área isolada (root dentro dos namespaces novos). Recebe tudo por variáveis de ambiente
# (o ambiente do processo de teste é zerado com env -i). O canal confiável é o descritor 9: o
# processo de teste é aberto com 9>&- e, rodando como outro usuário, não consegue abrir
# /proc/1/fd/9 (o PID 1 é root).
SCRIPT_PID1 = r'''
set -u
exec 9>&"$CANAL"
[ "$CANAL" != 9 ] && eval "exec $CANAL>&-"
echo "ns=$(readlink /proc/self/ns/pid)" >&9
# Raiz mínima (auditoria 8, N6): area.py monta num tmpfs novo só o que a área usa e troca a raiz (pivot_root). Nada do
# host fica visível (/opt, /var, /home, sockets e FIFOs do runner); toda montagem é somente leitura, menos /tmp e /run
# (tmpfs novos, que somem com o namespace); FIFO, socket ou dispositivo em /etc, no repositório, no node, na entrada
# ou nos lançadores reprova; link simbólico no repositório (fora de node_modules e .git) reprova. Com isso a lista
# permitida de escrita da auditoria 5 deixa de depender de remontar cada montagem do host: elas não existem aqui.
msg=$("$PY_CAIXA" -I -B -X pycache_prefix=/dev/null/sem-bytecode "$M/ops/area.py" raiz 2>&1 >/dev/null) || { echo "erro=raiz mínima: ${msg//$'\n'/?}" >&9; exit 90; }
cd / || exit 90
# Keyrings, ptrace, io_uring... (auditorias 6, 7 e 8): todo processo que roda código desta área (o confiável e as
# sessões) começa pelo lançador sem_chaveiro.py (seccomp antes do execvp). Conferido aqui antes de qualquer outra coisa.
"$PY_CAIXA" -I -B -X pycache_prefix=/dev/null/sem-bytecode "$SEM_CHAVEIRO" --verificar >/dev/null 2>&1 || { echo "erro=seccomp: o filtro dos keyrings do kernel não pôde ser aplicado" >&9; exit 90; }
# /tmp: uma pasta por usuário (o cache de compilação do tsx de um lado não pode ser envenenado pelo outro)
mkdir -m 0700 /tmp/confiavel && chown "$UID_ISOLADO:$UID_ISOLADO" /tmp/confiavel && chmod 0711 /tmp || { echo "erro=pastas temporárias" >&9; exit 90; }
cd /repo || exit 90
fab=""
if [ -n "$RPC" ]; then
  # Canal da camada A: tudo do root. O processo confiável só escreve pedidos (pelo grupo). O descritor 8 é aberto
  # antes de o processo confiável começar: a abertura dele nunca encontra o FIFO sem leitor (ENXIO).
  # A fábrica (area.py, root) abre cada sessão num namespace próprio de processos, montagem, rede e IPC (N1, N5): a
  # sessão não vê pastas, FIFOs nem sockets de outra; quando termina, o kernel encerra todos os processos e threads
  # dela, e a fábrica confere.
  mkdir -m 0711 /run/rpc && mkdir -m 0711 /run/rpc/sessoes && mkdir -m 0700 /run/rpc/novas \
    && mkfifo -m 0620 /run/rpc/pedidos && chown "0:$UID_ISOLADO" /run/rpc/pedidos && chmod 0620 /run/rpc/pedidos \
    && exec 8<>/run/rpc/pedidos || { echo "erro=canal" >&9; exit 90; }
  "$PY_CAIXA" -I -B -X pycache_prefix=/dev/null/sem-bytecode /ops/area.py fabrica 9>&- </dev/null >/dev/null &
  fab=$!
  exec 8>&-
fi
setpriv --reuid="$UID_ISOLADO" --regid="$UID_ISOLADO" --clear-groups --no-new-privs --inh-caps=-all --bounding-set=-all -- \
  env -i PATH="/node/bin:/usr/local/bin:/usr/bin:/bin" HOME=/tmp/confiavel TMPDIR=/tmp/confiavel LANG=C.UTF-8 TZ=UTC ${CI_CAIXA:+CI=true} NO_COLOR=1 \
  NODE_OPTIONS="$NODE_OPTIONS_CAIXA" PYTHONDONTWRITEBYTECODE=1 GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0='*' \
  PARIDADE_JSON="$PARIDADE_JSON" ${RPC:+RPC_DIR=/run/rpc RPC_SRC=/repo/src RPC_UID_BASE="$UID_BASE" RPC_UID_MAX="$UID_MAX"} \
  prlimit --nproc=768 --nofile=4096 --core=0 --fsize=268435456 -- "$PY_CAIXA" -I -B -X pycache_prefix=/dev/null/sem-bytecode "$SEM_CHAVEIRO" -- "$@" 9>&- </dev/null &
pid=$!
wait "$pid"; rc=$?
# As sessões não decidem nada: a fábrica encerra e confere todas antes da contagem de quem sobrou (com prazo; se ela
# não responder, é morta e a execução reprova). Processos do usuário confiável que sobraram NÃO são encerrados aqui:
# contam e reprovam.
if [ -n "$fab" ]; then
  kill -TERM "$fab" 2>/dev/null
  for i in $(seq 1 400); do
    proc_campos "$fab"; case $? in 1) break ;; 0) [ "$PROC_ESTADO" = Z ] && break ;; esac
    sleep 0.1
  done
  kill -9 "$fab" 2>/dev/null
  wait "$fab"; frc=$?
  estado=$(head -c 2000 /run/rpc/estado-fabrica 2>/dev/null)
  if [ "$frc" != 0 ] || [ "$estado" != ok ]; then
    echo "sessoes=encerramento das sessões não confirmado (fábrica: código $frc): ${estado//$'\n'/?}" >&9
  fi
fi
# Conta processos com pelo menos uma thread viva (auditoria 8, N1): um processo cuja thread principal saiu aparece como
# zumbi, mas as outras threads continuam rodando. Só um processo com TODAS as threads mortas não conta.
# A15-01 (16ª etapa): cada stat é lido INTEIRO pelo parser único (proc.sh, posto no começo deste script).
# A16-03 (17ª etapa): listar /proc/<pid>/task e ler cada thread não basta: um processo que troca de thread sem parar
# (a principal zumbi; cada thread cria a sucessora e sai) tem, a cada leitura, só threads que já saíram, e a sucessora
# não estava na listagem. Agora o processo conta se QUALQUER um destes vale: a thread principal não é zumbi; o kernel
# diz que o grupo tem mais de uma thread (proc_threads: signal->nr_threads, que inclui a principal zumbi e nunca fica
# abaixo de 2 enquanto existir outra thread); alguma thread listada está viva. Leitura ilegível ou fora do formato
# CONTA (falha fechada); só "o processo não existe mais" deixa de contar.
contar() {
  n=0
  for p in /proc/[0-9]*; do
    [ -d "$p" ] || continue
    pid=${p##*/}
    [ "$pid" = "$$" ] && continue
    vivo=0
    proc_campos "$pid"
    case $? in
      0) case "$PROC_ESTADO" in Z|X|x) ;; *) vivo=1 ;; esac ;;
      1) continue ;;
      *) vivo=1 ;;
    esac
    if [ "$vivo" = 0 ]; then
      proc_threads "$pid"
      case $? in
        0) [ "$PROC_THREADS" -gt 1 ] && vivo=1 ;;
        1) continue ;;
        *) vivo=1 ;;
      esac
    fi
    if [ "$vivo" = 0 ]; then
      for t in "$p"/task/[0-9]*; do
        [ -e "$t" ] || continue
        proc_ler_stat "$t/stat" "${t##*/}"
        case $? in
          0) case "$PROC_ESTADO" in Z|X|x) ;; *) vivo=1; break ;; esac ;;
          1) ;;
          *) vivo=1; break ;;
        esac
      done
    fi
    # o processo existe, mas nenhuma thread pôde ser listada: conta se ele ainda existir (falha fechada)
    if [ "$vivo" = 0 ] && [ ! -e "$p/task" ] && [ -e "$p" ]; then vivo=1; fi
    [ "$vivo" = 1 ] && n=$((n+1))
  done
}
# A17-03 (18ª etapa): percorrer /proc processo a processo não vê um processo que troca de PROCESSO sem parar (cada um
# cria o filho e sai antes de ser lido: o filho nasceu depois da listagem e o pai já sumiu). O kernel responde numa
# operação só: kill(-1, 0), feito por este PID 1, alcança todo processo do namespace de PID da área (inclusive os
# reparentados para cá, os descendentes, os zumbis e os de namespaces aninhados), menos o próprio PID 1 e quem chama.
# Como o fork cria o filho ANTES de o pai sair, sempre há um processo para ele achar. "No such process" (ESRCH) é a
# única resposta que prova a área vazia; qualquer outra (inclusive falta de permissão) conta como processo vivo.
area_vazia() {
  local resp
  resp=$( { export LC_ALL=C; kill -0 -1; } 2>&1 ) && return 1
  case "$resp" in *"No such process"*) return 0 ;; esac
  return 1
}
verificar() {
  contar
  if [ "$n" = 0 ] && ! area_vazia; then n=1; fi
}
verificar
i=0
while [ "$n" -gt 0 ] && [ "$i" -lt 30 ]; do sleep 0.1; verificar; i=$((i+1)); done
kill -9 -1 2>/dev/null
echo "rc=$rc" >&9
echo "restantes=$n" >&9
echo "fim=1" >&9
'''
# A15-01: o parser único de /proc/<pid>/stat vem do arquivo da pasta confiável (o mesmo que os scripts do PostgreSQL de
# teste usam) e entra no começo do script; o arquivo faz parte da identidade do executor (identidade_executor).
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "proc.sh"), encoding="utf-8") as _f:
    PROC_SH = _f.read()
SCRIPT_PID1 = PROC_SH + "\n" + SCRIPT_PID1


# ------------------------------------------------------------------------------------------
# Área isolada
# ------------------------------------------------------------------------------------------
def isolamento_disponivel():
    if os.geteuid() != 0:
        return "a área isolada exige root (no runner: sudo)"
    for b in ("unshare", "setpriv", "prlimit", "mount", "bash", "python3"):
        if not shutil.which(b):
            return f"ferramenta ausente: {b}"
    return None


def hash_arvore(raizes):
    """Hash de cada arquivo regular e destino de cada link sob as raízes (sem seguir links); node_modules fica de fora."""
    out = {}
    for r in raizes:
        if not r or not os.path.exists(r):
            continue
        if os.path.isfile(r):
            out[r] = hashlib.sha256(ler_bytes(r)).hexdigest()
            continue
        for base, dirs, arqs in os.walk(r):
            dirs[:] = sorted(d for d in dirs if d not in ("node_modules", ".git", ".next", "__pycache__"))
            for d in list(dirs):
                if os.path.islink(os.path.join(base, d)):
                    out[os.path.join(base, d)] = "link:" + os.readlink(os.path.join(base, d))
            for a in sorted(arqs):
                p = os.path.join(base, a)
                if os.path.islink(p):
                    out[p] = "link:" + os.readlink(p)
                elif os.path.isfile(p):
                    out[p] = hashlib.sha256(ler_bytes(p)).hexdigest()
    return out


def arquivos_do_runner():
    """Arquivos especiais do GitHub Actions (comandos de arquivo): não podem mudar durante a área isolada."""
    return [os.environ[k] for k in ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "GITHUB_STATE") if os.environ.get(k)]


def processos_no_namespace(ns):
    """Processos com alguma thread no namespace (thread a thread: o líder pode ser zumbi com outras threads vivas, N1)."""
    vivos = set()
    for t in glob.glob("/proc/[0-9]*/task/[0-9]*"):
        try:
            if os.readlink(os.path.join(t, "ns", "pid")) == ns:
                vivos.add(int(t.split("/")[2]))
        except OSError:
            continue
    return sorted(vivos)


# ------------------------------------------------------------------------------------------
# Ciclo de vida das áreas isoladas (auditoria 10, A10-05)
# ------------------------------------------------------------------------------------------
# Um SIGTERM no executor durante caixa() virava SystemExit dentro do communicate(): a exceção saía sem encerrar o
# unshare, o PID 1 da área e o processo do patch (que ficavam vivos sem prazo), e a limpeza era declarada "ok". Agora
# cada área aberta fica registrada; qualquer saída de caixa() que não seja o fim normal (sinal, exceção) encerra o
# grupo do unshare (o --kill-child mata o PID 1 e, com ele, todo o namespace de PIDs), espera o fim e CONFERE, thread a
# thread, que nada do namespace sobrou. Se sobrar, ou se não der para conferir, é falha registrada (a limpeza não é
# declarada concluída) e o resultado é reprovado. O unshare também morre se o executor morrer (PR_SET_PDEATHSIG).
CAIXAS_ATIVAS = {}          # pid do unshare → {"proc", "ns"}
SINAIS_ENCERRAMENTO = {signal.SIGTERM, signal.SIGHUP, signal.SIGINT}
# A10-05 (15ª etapa): causa do travamento na CI. O handler de sinal do Python roda no próximo ponto de checagem do
# interpretador, e esse ponto pode estar dentro de uma finalização: um arquivo aberto sem "with" e solto
# (hashlib.sha256(open(p).read())) é fechado pelo coletor, e o CPython DESCARTA em silêncio o erro levantado ali
# (_PyIOBase_finalize). O SystemExit do SIGTERM sumia e o executor seguia até o tempo da área (120s). Duas defesas:
# o sinal fica anotado (SINAL_PENDENTE) e é repetido nos pontos de controle de caixa(); e as leituras do executor
# fecham o arquivo explicitamente (ler_bytes/ler_texto), sem finalização implícita.
SINAL_PENDENTE = None


def ao_sinal(n, _quadro):
    """Handler de SIGTERM/SIGHUP/SIGINT: anota o sinal e levanta SystemExit(128 + n)."""
    global SINAL_PENDENTE
    SINAL_PENDENTE = n
    raise SystemExit(128 + n)


def instalar_sinais():
    for s_ in SINAIS_ENCERRAMENTO:
        signal.signal(s_, ao_sinal)


def conferir_sinal_pendente():
    """Repete o SystemExit de um sinal já recebido cujo erro o interpretador descartou (ver acima). Um sinal recebido
    nunca é esquecido: depois dele, todo ponto de controle encerra."""
    if SINAL_PENDENTE is not None:
        raise SystemExit(128 + SINAL_PENDENTE)


def sinal_recebido():
    """A15-04: o sinal de encerramento já recebido (anotado pelo handler) ou pendente (bloqueado na etapa final)."""
    if SINAL_PENDENTE is not None:
        return SINAL_PENDENTE
    pendentes = signal.sigpending() & SINAIS_ENCERRAMENTO
    return int(min(pendentes)) if pendentes else None


def restaurar_mascara_sem_interromper(mascara):
    """A16-06 (17ª etapa): volta a máscara de sinais EXATA de antes (SIG_SETMASK, nunca "desbloquear tudo") num caminho
    de exceção, sem que um sinal de encerramento pendente vire outro SystemExit por cima da exceção original. Os
    pendentes são consumidos e anotados em SINAL_PENDENTE; durante a troca, os handlers dos sinais de encerramento só
    anotam e depois voltam a ser exatamente os de antes (só na thread principal, a única que pode trocar handler)."""
    global SINAL_PENDENTE
    principal = threading.current_thread() is threading.main_thread()
    anteriores = {s_: signal.getsignal(s_) for s_ in SINAIS_ENCERRAMENTO} if principal else {}

    def anota(n, _quadro):
        global SINAL_PENDENTE
        if SINAL_PENDENTE is None:
            SINAL_PENDENTE = n
    try:
        for s_ in anteriores:
            signal.signal(s_, anota)
        while True:
            x = signal.sigtimedwait(SINAIS_ENCERRAMENTO, 0)
            if x is None:
                break
            if SINAL_PENDENTE is None:
                SINAL_PENDENTE = x.si_signo
        signal.pthread_sigmask(signal.SIG_SETMASK, mascara)
    finally:
        for s_, h in anteriores.items():
            signal.signal(s_, h)


def interrompido(rel, sinal):
    """A15-04: o relatório de uma execução interrompida no fim: reprovado, com o sinal registrado."""
    registrar(rel, {"camada": "encerramento do executor", "ok": False,
                    "problemas": [f"execução interrompida pelo sinal {signal.Signals(sinal).name} na etapa final: não é aprovação"]})
    rel["estado"] = "reprovado"
    return "reprovado", 128 + int(sinal)


def ler_bytes(p):
    with open(p, "rb") as f:
        return f.read()


def ler_texto(p, **kw):
    with open(p, **kw) as f:
        return f.read()
FALHAS_ENCERRAMENTO = []    # problemas de encerramento das áreas (entram na limpeza e reprovam)
ESPERA_ENCERRAMENTO = 30


def _morrer_com_o_executor():
    """preexec do unshare: SIGKILL quando o executor (o pai) morre, inclusive por SIGKILL."""
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:   # PR_SET_PDEATHSIG
        os._exit(97)
    if os.getppid() == 1:                               # o pai já morreu entre o fork e o prctl
        os._exit(97)
    os.setsid()
    # A10-05 (15ª etapa): o pai cria a área com SIGTERM/SIGHUP/SIGINT bloqueados (a máscara passa pelo fork e pelo exec);
    # a área começa com a máscara normal. Sinal pendente não passa pelo fork, então nada fica represado aqui.
    signal.pthread_sigmask(signal.SIG_UNBLOCK, SINAIS_ENCERRAMENTO)


def namespace_da_caixa(pid):
    """Namespace de PIDs da área (o do PID 1, filho do unshare). '' se não der para ler."""
    try:
        filhos = ler_texto(f"/proc/{pid}/task/{pid}/children").split()
        for f in filhos:
            ns = os.readlink(f"/proc/{f}/ns/pid")
            if ns != os.readlink("/proc/self/ns/pid"):
                return ns
    except OSError:
        pass
    return ""


def matar_e_conferir(ns, espera=None):
    """SIGKILL em tudo que ainda está no namespace, até ESPERA_ENCERRAMENTO segundos. Devolve o que sobrou."""
    fim = time.time() + (ESPERA_ENCERRAMENTO if espera is None else espera)
    while True:
        vivos = processos_no_namespace(ns)
        if not vivos or time.time() > fim:
            return vivos
        for v in vivos:
            try:
                os.kill(v, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.2)


def encerrar_caixa(pid, motivo, reg=None):
    """Encerra a área do unshare `pid` e confere que nada sobrou. Devolve os problemas (vazio = encerrada).
    reg (A10-05): a área ainda não registrada em CAIXAS_ATIVAS (falha no próprio registro) é encerrada do mesmo jeito."""
    reg = reg or CAIXAS_ATIVAS.get(pid)
    if not reg:
        return []
    proc = reg["proc"]
    ns = reg.get("ns") or namespace_da_caixa(pid)
    problemas = []
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError as e:
        problemas.append(f"área isolada ({motivo}): o grupo do unshare não pôde ser encerrado: {e.strerror}")
    try:
        proc.wait(timeout=ESPERA_ENCERRAMENTO)
    except subprocess.TimeoutExpired:
        problemas.append(f"área isolada ({motivo}): o unshare não terminou em {ESPERA_ENCERRAMENTO}s")
    vivos = []
    if ns:
        vivos = matar_e_conferir(ns)
        if vivos:
            problemas.append(f"área isolada ({motivo}): processos do namespace ainda vivos depois do encerramento: {vivos}")
    elif proc.returncode is None:
        problemas.append(f"área isolada ({motivo}): namespace desconhecido e o unshare não terminou (não dá para conferir)")
    CAIXAS_ATIVAS.pop(pid, None)
    FALHAS_ENCERRAMENTO.extend(problemas)
    return problemas


def encerrar_todas_as_caixas(motivo):
    problemas = []
    for pid in list(CAIXAS_ATIVAS):
        problemas += encerrar_caixa(pid, motivo)
    return problemas


def caixa(comando, repo=ROOT, testes=None, entrada=None, timeout=TIMEOUT, protegidos=(), paridade=False, node_modules=None, rpc=False, ci=False,
          node_prefix=None):
    """Roda `comando` na área isolada. Devolve o que aconteceu, decidido pelo host:
    {"ok_execucao", "rc", "restantes", "ns_encerrado", "tempo_esgotado", "hashes_ok", "stdout", "stderr", "problemas"}."""
    conferir_sinal_pendente()
    problema = isolamento_disponivel()
    if problema:
        return {"ok_execucao": False, "problemas": [problema], "stdout": "", "stderr": "", "rc": None}
    node = shutil.which("node")
    node_dir = node_prefix or (os.path.dirname(os.path.dirname(os.path.realpath(node))) if node else "")
    m = tempfile.mkdtemp(prefix="caixa-", dir=base_temp())
    # A10-05: a pasta da área some em qualquer saída (fim normal, sinal no meio do pós-processamento, erro)
    try:
        os.chmod(m, 0o755)
        for d in ("raiz", "ops"):
            os.mkdir(os.path.join(m, d))
        # lançadores (seccomp e peças root da área): cópias do root, somente leitura, fora do repositório testado
        for orig in (SEM_CHAVEIRO, AREA):
            destino = os.path.join(m, "ops", os.path.basename(orig))
            shutil.copyfile(orig, destino)
            os.chmod(destino, 0o444)
        os.chmod(os.path.join(m, "ops"), 0o555)
        vigiados = [os.path.join(repo, x) for x in ("src", "supabase", "tests", ".github", "package.json", "package-lock.json", "tsconfig.json")]
        vigiados += [testes, entrada] + list(protegidos) + arquivos_do_runner()
        antes = hash_arvore([v for v in vigiados if v])
        r, w = os.pipe()
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "CANAL": str(w), "M": m, "REPO": repo, "TESTES": testes or "",
               "ENTRADA": entrada or "", "NODE_DIR": node_dir, "UID_ISOLADO": str(UID_ISOLADO),
               "NODE_MODULES": node_modules or "", "NODE_OPTIONS_CAIXA": NODE_OPTIONS, "PARIDADE_JSON": "/entrada/paridade.json" if paridade else "",
               "UID_BASE": str(UID_PATCH_BASE), "UID_MAX": str(UID_PATCH_MAX), "RPC": "1" if rpc else "", "CI_CAIXA": "1" if ci else "",
               "SEM_CHAVEIRO": "/ops/sem_chaveiro.py", "PY_CAIXA": PY_CAIXA, "RPC_SERVIDOR": "/repo/.github/ops/rpc/servidor.cjs"}
        cmd = ["unshare", "--mount", "--pid", "--net", "--ipc", "--uts", "--fork", "--kill-child", "--mount-proc", "--propagation", "private",
               "bash", "-c", SCRIPT_PID1, "pid1", *comando]
        esgotado = False
        t0 = time.time()
        # A10-05 (15ª etapa): seção crítica. Entre a criação do unshare e o registro da área, um sinal tratado (SystemExit
        # no handler) deixava a área viva e fora de CAIXAS_ATIVAS: nada a encerrava nem conferia (só a morte do executor,
        # por PR_SET_PDEATHSIG). Os sinais de encerramento ficam bloqueados desde antes do Popen até o registro; o
        # sinal que chegar nesse intervalo fica pendente e é tratado já dentro do try abaixo, que encerra e confere. O
        # executor tem uma thread só (a máscara desta thread decide a entrega). A máscara anterior é restaurada, não
        # "desbloqueada": quem chamou com os sinais bloqueados continua com eles bloqueados.
        mascara = signal.pthread_sigmask(signal.SIG_BLOCK, SINAIS_ENCERRAMENTO)
        try:
            proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(w,), preexec_fn=_morrer_com_o_executor)
        except BaseException:
            # o Popen que falha não deixa filho (falha antes do fork, ou o filho que não chegou ao exec já foi colhido)
            os.close(w)
            os.close(r)
            shutil.rmtree(m, ignore_errors=True)
            signal.pthread_sigmask(signal.SIG_SETMASK, mascara)
            raise
        reg = {"proc": proc, "ns": ""}
        try:
            CAIXAS_ATIVAS[proc.pid] = reg
        except BaseException:
            # o registro falhou: a área criada é encerrada e conferida aqui mesmo (nunca fica sem dono)
            encerrar_caixa(proc.pid, "registro da área falhou", reg=reg)
            os.close(w)
            os.close(r)
            shutil.rmtree(m, ignore_errors=True)
            signal.pthread_sigmask(signal.SIG_SETMASK, mascara)
            raise
        os.close(w)
        try:
            signal.pthread_sigmask(signal.SIG_SETMASK, mascara)   # sinal pendente é tratado aqui, já com a área registrada
            conferir_sinal_pendente()   # sinal recebido na preparação cujo SystemExit foi descartado
            # a espera é em fatias de 1s (o communicate retomado não perde saída): um sinal descartado durante a espera
            # também encerra a área em até 1s, e não só no fim do tempo
            limite = time.time() + timeout
            while True:
                try:
                    out, err = proc.communicate(timeout=max(0.01, min(1.0, limite - time.time())))
                    break
                except subprocess.TimeoutExpired:
                    conferir_sinal_pendente()
                    if time.time() >= limite:
                        esgotado = True
                        os.killpg(proc.pid, signal.SIGKILL)
                        out, err = proc.communicate()
                        break
        except BaseException:
            # sinal (SystemExit), Ctrl+C ou erro: a área é encerrada e conferida ANTES de a exceção seguir
            mascara_enc = signal.pthread_sigmask(signal.SIG_BLOCK, SINAIS_ENCERRAMENTO)   # um segundo sinal não interrompe
            try:
                CAIXAS_ATIVAS[proc.pid]["ns"] = namespace_da_caixa(proc.pid)
                encerrar_caixa(proc.pid, "interrompida")
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, mascara_enc)
            os.close(r)
            shutil.rmtree(m, ignore_errors=True)
            raise
        CAIXAS_ATIVAS.pop(proc.pid, None)
        canal = b""
        while True:
            bloco = os.read(r, 65536)
            if not bloco:
                break
            canal += bloco
        os.close(r)
        info = dict(l.split("=", 1) for l in canal.decode("utf-8", "replace").split("\n") if "=" in l)
        ns = info.get("ns", "")
        vivos = processos_no_namespace(ns) if ns else []
        if vivos:
            # A10-05: o que sobrou é registrado como problema (abaixo) E encerrado de fato, com conferência
            sobra = matar_e_conferir(ns)
            if sobra:
                FALHAS_ENCERRAMENTO.append(f"área isolada: processos do namespace ainda vivos depois do encerramento: {sobra}")
        depois = hash_arvore([v for v in vigiados if v])
        mudaram = sorted(p for p in set(antes) | set(depois) if antes.get(p) != depois.get(p))
        shutil.rmtree(m, ignore_errors=True)
        problemas = []
        if "erro" in info:
            problemas.append(f"área isolada não montou: {info['erro']}")
        if "sessoes" in info:
            problemas.append(info["sessoes"])
        if esgotado:
            problemas.append(f"tempo esgotado ({timeout}s): árvore de processos encerrada à força")
        elif info.get("fim") != "1":
            problemas.append("a área isolada não confirmou o término (canal confiável incompleto)")
        restantes = int(info["restantes"]) if info.get("restantes", "").isdigit() else -1
        if restantes > 0:
            problemas.append(f"{restantes} processo(s) continuavam vivos depois do fim do teste (encerrados à força)")
        if vivos:
            problemas.append(f"processos da área isolada ainda vivos no host: {vivos}")
        if mudaram:
            problemas.append("arquivos confiáveis ou do runner mudaram durante a execução: " + ", ".join(os.path.relpath(p, "/") for p in mudaram[:8]))
        rc = int(info["rc"]) if info.get("rc", "").lstrip("-").isdigit() else None
        return {"ok_execucao": not problemas, "rc": rc, "restantes": restantes, "ns_encerrado": bool(ns) and not vivos,
                "tempo_esgotado": esgotado, "hashes_ok": not mudaram, "segundos": round(time.time() - t0, 1),
                "stdout": out.decode("utf-8", "replace"), "stderr": err.decode("utf-8", "replace"), "problemas": problemas}
    finally:
        shutil.rmtree(m, ignore_errors=True)


# ------------------------------------------------------------------------------------------
# Conferência (camada C)
# ------------------------------------------------------------------------------------------
def declaracoes(texto):
    """Quantos test()/it() estão escritos no código (comentários e strings não contam)."""
    _semc, est = politica.sanitizar(texto)
    return len(DECLARACAO.findall(est))


def proibidos(texto):
    semc, _est = politica.sanitizar(texto)
    return [motivo for motivo, rx in PROIBIDO_EM_TESTE if re.search(rx, semc, re.ASCII)]


def conferir_tap(tap, arquivos, esperado, rc):
    """Decide sozinho se a suíte passou. TAP estrito: um plano, numeração 1..N sem repetição,
    um único resumo, nada depois dele; código de saída vindo do canal confiável."""
    linhas = tap.split("\n")
    problemas = []
    if rc != 0:
        problemas.append(f"executor de testes saiu com código {rc}")
    planos = [l for l in linhas if re.fullmatch(r"1\.\.\d+", l)]
    numeros = [int(m.group(2)) for m in (LINHA_TOPO.match(l) for l in linhas) if m]
    posicoes = {c: [i for i, l in enumerate(linhas) if re.fullmatch(rf"# {c} [0-9.]+", l)] for c in RESUMO_CAMPOS}
    contagem = {}
    if any(len(v) != 1 for v in posicoes.values()):
        problemas.append("relatório sem um único resumo final (suíte interrompida ou relatório adulterado)")
    else:
        for c in RESUMO_CAMPOS:
            valor = linhas[posicoes[c][0]].split()[2]
            contagem[c] = float(valor) if c == "duration_ms" else int(valor)
        ultimo = max(v[0] for v in posicoes.values())
        primeiro = min(v[0] for v in posicoes.values())
        if [l for l in linhas[ultimo + 1:] if l.strip()]:
            problemas.append("há conteúdo depois do resumo final (relatório adulterado)")
        if ultimo - primeiro != len(RESUMO_CAMPOS) - 1:
            problemas.append("resumo final fora do formato (relatório adulterado)")
    if len(planos) != 1:
        problemas.append(f"relatório com {len(planos)} plano(s) de testes (esperado 1)")
    elif numeros != list(range(1, int(planos[0][3:]) + 1)):
        problemas.append("numeração dos testes repetida, fora de ordem ou incompleta (relatório adulterado)")
    falhos = sorted({m.group(3) for m in (LINHA_TOPO.match(l) for l in linhas) if m and m.group(1) == "not ok"
                     and not any(m.group(3) == a or m.group(3).endswith("/" + a) for a in arquivos)})
    pseudo = []
    for l in linhas:
        m = LINHA_TOPO.match(l)
        if m and any(m.group(3) == a or m.group(3).endswith("/" + a) for a in arquivos):
            pseudo.append(m.group(3))
    if pseudo:
        problemas.append("arquivo de teste terminou sem reportar os testes (encerrado ou interrompido): " + ", ".join(sorted(set(pseudo)))[:300])
    rotulos = {"fail": "falharam", "cancelled": "cancelados", "skipped": "ignorados (skip)", "todo": "pendentes (todo)"}
    for campo, rotulo in rotulos.items():
        if contagem.get(campo, 0):
            problemas.append(f"{contagem[campo]} teste(s) {rotulo}")
    executados = contagem.get("tests", 0) - len(pseudo)
    if contagem and contagem.get("pass") != contagem.get("tests"):
        problemas.append(f"aprovados ({contagem.get('pass')}) diferente de executados ({contagem.get('tests')})")
    if executados < esperado:
        problemas.append(f"executou {executados} teste(s), mas o código declara pelo menos {esperado}")
    return {"ok": not problemas, "problemas": problemas, "contagem": contagem, "executados": executados, "esperado": esperado, "falhos": falhos}


def rodar_node_test(arquivos, esperado, testes=None, entrada=None, paridade=False, repo=ROOT, timeout=TIMEOUT, node_modules=None, rpc=False, concorrencia=None, ci=False,
                    node_prefix=None):
    """node:test (tsx da main) na área isolada; o TAP sai pela saída padrão e o host confere.

    rpc=True (camada A): o código de src/ roda em OUTRO processo e outro usuário (um por sessão); o
    processo dos testes confiáveis só recebe dados dele (.github/ops/rpc). Assim o código do patch não
    alcança node:assert, node:test, a contagem nem o relatório."""
    pre = ["--require", "./.github/ops/rpc/cliente.cjs"] if rpc else []
    cmd = ["node_modules/.bin/tsx", "--tsconfig", "tsconfig.json", *pre, "--test", *([f"--test-concurrency={concorrencia}"] if concorrencia else []),
           "--test-reporter=tap", "--test-reporter-destination=stdout", *arquivos]
    ex = caixa(cmd, repo=repo, testes=testes, entrada=entrada, timeout=timeout, paridade=paridade, node_modules=node_modules, rpc=rpc, ci=ci,
               node_prefix=node_prefix)
    res = conferir_tap(ex["stdout"], arquivos, esperado, ex.get("rc"))
    res["problemas"] = ex["problemas"] + res["problemas"]
    res["ok"] = res["ok"] and ex["ok_execucao"]
    res["execucao"] = {k: ex.get(k) for k in ("rc", "restantes", "ns_encerrado", "tempo_esgotado", "hashes_ok", "segundos")}
    res["saida_final"] = (ex["stdout"][-1500:] + "\n" + ex["stderr"][-800:]).strip()
    return res


def rodar_resumo_isolado(cmd, testes=None, repo=ROOT, timeout=TIMEOUT, node_modules=None, node_prefix=None):
    """Suítes com resumo próprio ("N passaram, M falharam") na área isolada."""
    ex = caixa(cmd, repo=repo, testes=testes, timeout=timeout, node_modules=node_modules, node_prefix=node_prefix)
    problemas = list(ex["problemas"])
    m = RESUMO_TEXTO.search(ex["stdout"].rstrip())
    if ex.get("rc") != 0:
        problemas.append(f"saiu com código {ex.get('rc')}")
    total = 0
    if not m:
        problemas.append("sem resumo final (suíte interrompida?)")
    elif int(m.group(2)) != 0 or int(m.group(1)) == 0:
        problemas.append(m.group(0))
    else:
        total = int(m.group(1))
    return {"ok": not problemas, "problemas": problemas, "executados": total,
            "execucao": {k: ex.get(k) for k in ("rc", "restantes", "ns_encerrado", "tempo_esgotado", "hashes_ok", "segundos")},
            "saida_final": ex["stdout"][-800:] + ex["stderr"][-400:]}


def ambiente_python_filho():
    """Ambiente dos filhos do executor sem as variáveis que mudam o Python (o -I já as ignora; aqui elas nem chegam)."""
    return {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}


def rodar_resumo_host(cmd, timeout=TIMEOUT, cwd=None):
    """Suítes confiáveis do host: código 0 E resumo com 0 falhas. cwd: o repositório avaliado (padrão: o checkout)."""
    amb = {k: v for k, v in ambiente_python_filho().items() if not re.search(r"TOKEN|SECRET|PASSWORD|PRIVATE|CREDENTIAL|_KEY$|^ACTIONS_", k)}
    try:
        r = subprocess.run(cmd, cwd=cwd or ROOT, env=amb, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "problemas": [f"tempo esgotado ({timeout}s)"], "executados": 0}
    print(r.stdout[-5000000:] + r.stderr[-1000:])  # inteiro (até 5 MB): cada ataque do autoteste é evidência no log da CI
    m = RESUMO_TEXTO.search(r.stdout.rstrip())
    problemas = []
    if r.returncode != 0:
        problemas.append(f"saiu com código {r.returncode}")
    if not m:
        problemas.append("sem resumo final (suíte interrompida?)")
    elif int(m.group(2)) != 0 or int(m.group(1)) == 0:
        problemas.append(m.group(0))
    return {"ok": not problemas, "problemas": problemas, "executados": int(m.group(1)) if m else 0}


# ------------------------------------------------------------------------------------------
# Orquestração
# ------------------------------------------------------------------------------------------
def git(*a):
    return subprocess.run(["git", "-c", "safe.directory=*", *a], cwd=ROOT, capture_output=True, text=True)


AREA_CONFIANCA = (".github", "tests/seguranca")


def blob_git(dados):
    return hashlib.sha1(b"blob %d\0" % len(dados) + dados).hexdigest()


def commit_existe(sha):
    return git("cat-file", "-e", f"{sha}^{{commit}}").returncode == 0


def arvore_git(ref, pastas=None, raiz=None):
    """A16-04 (17ª etapa): ÚNICO leitor de "git ls-tree" do executor. [(caminho, modo, tipo, blob)] de tudo que o commit
    rastreia (pastas=None, com --full-tree) ou só das pastas dadas. Saída separada por NUL (-z) e lida em BYTES: sem -z o
    git põe entre aspas e com escapes octais os nomes com caracteres fora do ASCII, aspas, barra invertida ou controle
    ("src/lib/a\\303\\247\\303\\243o.ts"), e o caminho deixava de ser o do disco. O nome é decodificado como o Python
    decodifica os nomes do disco (os.fsdecode: UTF-8 com surrogateescape), sem normalização Unicode: o mesmo arquivo tem
    a mesma identidade aqui, no os.walk da cópia e no liberador. Registro fora do formato → None (falha fechada)."""
    args = ["git", "-c", "safe.directory=*", "ls-tree", "-r", "-z"] + (["--full-tree", ref] if pastas is None else [ref, "--", *pastas])
    r = subprocess.run(args, cwd=raiz or ROOT, capture_output=True)
    if r.returncode != 0:
        return None
    out = []
    for reg in r.stdout.split(b"\0"):
        if not reg:
            continue
        meta, sep, caminho = reg.partition(b"\t")
        partes = meta.split(b" ")
        if not sep or not caminho or len(partes) != 3:
            return None
        try:
            modo, tipo, blob = (x.decode("ascii", "strict") for x in partes)
        except UnicodeDecodeError:
            return None
        out.append((os.fsdecode(caminho), modo, tipo, blob))
    return out


def manifesto(sha, pastas):
    """{caminho: blob} de cada arquivo das pastas no commit confiável (a lista e o conteúdo esperados)."""
    itens = arvore_git(sha, pastas)
    if itens is None:
        return None
    return {caminho: blob for caminho, _modo, _tipo, blob in itens}


def diferencas_area_confianca(sha, pastas=AREA_CONFIANCA, raiz=None):
    """Arquivos de .github e tests/seguranca que não batem com o commit confiável (lista e conteúdo,
    inclusive arquivos não rastreados, renomeados ou apagados)."""
    esperado = manifesto(sha, pastas)
    if esperado is None:
        return [f"não foi possível ler {sha}"]
    raiz = raiz or ROOT
    atual = {}
    for pasta in pastas:
        for base, dirs, arqs in os.walk(os.path.join(raiz, pasta)):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for a in arqs:
                p = os.path.join(base, a)
                atual[os.path.relpath(p, raiz)] = blob_git(ler_bytes(p))
    return sorted(c for c in set(esperado) | set(atual) if esperado.get(c) != atual.get(c))


def conferir_main(remoto, sha):
    """A main remota ainda aponta para o commit usado como referência? (None = sim; texto = problema)."""
    r = subprocess.run(["git", "-c", "safe.directory=*", "ls-remote", remoto, "refs/heads/main"], cwd=ROOT,
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0 or not r.stdout.strip():
        return f"não foi possível consultar a main em {remoto}"
    atual = r.stdout.split()[0]
    return None if atual == sha else f"a main mudou durante a validação ({sha[:12]} → {atual[:12]}): rode de novo com a branch atualizada"


def conferir_copia(testes, esperado):
    """A cópia confiável ainda bate com o manifesto do git (mesma lista, mesmo blob)? Lista os problemas."""
    raiz = os.path.dirname(testes)
    obtido = {}
    for base, _dirs, arqs in os.walk(testes):
        for a in arqs:
            p = os.path.join(base, a)
            obtido[os.path.relpath(p, raiz)] = blob_git(ler_bytes(p))
    dif = sorted(c for c in set(esperado) | set(obtido) if esperado.get(c) != obtido.get(c))
    return ["testes confiáveis diferem do commit (hash git): " + ", ".join(dif[:8])] if dif else []


def extrair_confiaveis(sha=None, diretorio=None):
    """Testes confiáveis numa pasta do root, somente leitura.
    Com sha: vêm do commit da main (git archive) e cada arquivo é conferido contra o manifesto do
    git (mesma lista, mesmo blob). Devolve (pasta tests, manifesto, problemas)."""
    destino = tempfile.mkdtemp(prefix="confiaveis-", dir=base_temp())
    os.chmod(destino, 0o755)
    testes = os.path.join(destino, "tests")
    problemas = []
    esperado = None
    try:
        if sha:
            esperado = manifesto(sha, ("tests",))
            arq = subprocess.run(["git", "-c", "safe.directory=*", "archive", sha, "tests"], cwd=ROOT, capture_output=True)
            if esperado is None or arq.returncode != 0:
                problemas.append(f"não foi possível recuperar os testes confiáveis do commit {sha[:12]}")
            else:
                subprocess.run(["tar", "-x", "-C", destino], input=arq.stdout, check=True)
                problemas += conferir_copia(testes, esperado)
        else:
            shutil.copytree(os.path.join(diretorio, "tests"), testes, symlinks=False,
                            ignore=shutil.ignore_patterns("__pycache__", "node_modules"))
    except (OSError, subprocess.CalledProcessError) as e:
        problemas.append(f"falha ao extrair os testes confiáveis: {e}")
    if os.path.isdir(testes):
        for base, dirs, arqs in os.walk(testes):
            for d in dirs:
                os.chmod(os.path.join(base, d), 0o555)
            for a in arqs:
                os.chmod(os.path.join(base, a), 0o444)
        os.chmod(testes, 0o555)
    else:
        os.makedirs(testes, exist_ok=True)
    return testes, esperado, problemas


def links_no_repositorio(raiz=None):
    """Links simbólicos (arquivo ou pasta) no repositório, no disco e no índice do git, e submódulos. Vale para
    PRs de agentes e de pessoas: o projeto não usa nenhum, e um link faz um arquivo do patch parecer de outra área."""
    raiz = raiz or ROOT
    achados = set()
    for base, dirs, arqs in os.walk(raiz):
        for x in dirs + arqs:
            if os.path.islink(os.path.join(base, x)):
                achados.add(os.path.relpath(os.path.join(base, x), raiz))
        if base == raiz:
            dirs[:] = [d for d in dirs if d not in ("node_modules", ".git", ".next")]
    r = subprocess.run(["git", "-c", "safe.directory=*", "ls-files", "-s", "-z"], cwd=raiz, capture_output=True, text=True)
    for item in (r.stdout.split("\0") if r.returncode == 0 else []):
        if item[:6] in ("120000", "160000"):
            achados.add(item.split("\t", 1)[1])
    return sorted(achados)


def arquivos_alterados(sha, raiz=None, lista=None):
    """Arquivos que diferem do commit confiável (novos, alterados ou apagados), fora de tests/ e .github/ (que têm
    conferência própria). Todos, e não só .ts: o Node carrega como código um arquivo de qualquer extensão.
    lista (auditoria 8): o conteúdo da cópia imutável [(caminho, modo, blob)]: é ele que roda, sem nada ignorado."""
    raiz = raiz or ROOT
    esperado = manifesto(sha, (".",))
    if esperado is None:
        return None
    if lista is not None:
        ref = {c: b for c, b in esperado.items() if not c.startswith(("tests/", ".github/"))}
        atual = {c: b for c, _m, b in lista if not c.startswith(("tests/", ".github/"))}
        return sorted(c for c in set(ref) | set(atual) if ref.get(c) != atual.get(c))
    atual = {}
    for base, dirs, arqs in os.walk(raiz):
        if base == raiz:
            dirs[:] = [d for d in dirs if d not in ("node_modules", ".git", ".next", "tests", ".github")]
        for a in arqs:
            p = os.path.join(base, a)
            rel = os.path.relpath(p, raiz)
            if os.path.isfile(p) and not os.path.islink(p):
                atual[rel] = blob_git(ler_bytes(p))
    ref = {c: b for c, b in esperado.items() if not c.startswith(("tests/", ".github/"))}
    # Só os artefatos que o typecheck/build geram ficam de fora (auditoria 5: não basta estar no .gitignore; um arquivo
    # ignorado presente na pasta participa da execução 5 e precisa participar da 5b também)
    for c in [c for c in atual if c not in ref and GERADOS.fullmatch(c)]:
        atual.pop(c, None)
    return sorted(c for c in set(ref) | set(atual) if ref.get(c) != atual.get(c))


def arvore_com_um_arquivo(sha, arquivo, origem=None):
    """Pasta do root (no tmpfs privado) com a main (commit confiável, reconstruída dos objetos conferidos) e SÓ um arquivo
    do patch, vindo da cópia imutável (origem). .github vem da cópia (área de confiança já conferida); tests/ e
    node_modules entram montados."""
    origem = origem or ROOT
    base = tempfile.mkdtemp(prefix="isolada-", dir=base_temp())
    d = os.path.join(base, "repo")
    extrair_commit(sha, d)
    for base_, dirs, _arqs in os.walk(d):
        os.chmod(base_, 0o755)
    shutil.rmtree(os.path.join(d, ".github"), ignore_errors=True)
    shutil.copytree(os.path.join(origem, ".github"), os.path.join(d, ".github"), ignore=shutil.ignore_patterns("__pycache__"))
    os.makedirs(os.path.join(d, "node_modules"), exist_ok=True)
    os.makedirs(os.path.join(d, "tests"), exist_ok=True)
    o, destino = os.path.join(origem, arquivo), os.path.join(d, arquivo)
    if os.path.lexists(destino):
        os.remove(destino)
    if os.path.lexists(o):
        os.makedirs(os.path.dirname(destino), exist_ok=True)
        shutil.copyfile(o, destino, follow_symlinks=False)
    for b, dirs, arqs in os.walk(d):
        os.chmod(b, 0o755)
        for a in arqs:
            os.chmod(os.path.join(b, a), 0o644)
    return d


def execucao_isolada(sha, alterados, arquivos, esperado, confiaveis, node_modules=None, timeout=TIMEOUT, copia=None):
    """Os testes confiáveis, uma vez por arquivo alterado, sobre a main com só aquele arquivo do patch.
    Devolve {arquivo: resultado}. Se um arquivo só passa quando os outros estão presentes, ou depende deles ou
    está sendo mascarado por eles: não dá para distinguir com segurança, então não é aprovado."""
    out = {}
    nm = (copia or {}).get("node_modules") or node_modules or os.path.realpath(os.path.join(ROOT, "node_modules"))
    for a in alterados:
        try:
            d = arvore_com_um_arquivo(sha, a, origem=(copia or {}).get("repo"))
        except (OSError, ValueError) as e:
            out[a] = {"ok": False, "problemas": [f"área isolada não montou: árvore da execução isolada: {e}"], "executados": 0}
            continue
        try:
            out[a] = rodar_node_test(arquivos, esperado, testes=confiaveis, repo=d, node_modules=nm, rpc=True, timeout=timeout,
                                     node_prefix=(copia or {}).get("node"))
        finally:
            shutil.rmtree(os.path.dirname(d), ignore_errors=True)
    return out


# ------------------------------------------------------------------------------------------
# Cópia imutável do que roda (auditoria 8, N2)
# ------------------------------------------------------------------------------------------
# Antes, a área montava o checkout do runner (somente leitura por dentro, mas gravável pelo host): um processo do runner
# que sobrou de uma etapa anterior trocava src/lib/utils.ts durante a execução, o código trocado rodava, e a restauração
# antes da conferência final escondia tudo. Agora a área NUNCA executa arquivos do checkout:
#   1. o namespace de montagem do executor fica privado e ganha um tmpfs do root (area_privada): o que está lá não
#      aparece para nenhum processo do host, nem pelo caminho;
#   2. o commit testado é reconstruído ali a partir dos objetos do git, e CADA objeto (commit, árvores, blobs) é conferido
#      pelo próprio hash: um objeto adulterado no .git não passa;
#   3. node_modules e o binário do node também são copiados para lá (só pastas, arquivos comuns e links que não saem da
#      pasta), com hash registrado; a área monta essas cópias, somente leitura;
#   4. no fim, a cópia é conferida de novo contra o commit e os hashes.
# Limite (docs/seguranca/protecao-estrutural.md): o root do host continua podendo tudo; um PR de pessoa controla a própria
# CI (E-1). Processos que etapas anteriores deixaram rodando são encerrados antes (encerrar_residuais).
class ObjetosGit:
    """Objetos do git lidos por `git cat-file --batch`, cada um conferido pelo próprio hash (SHA-1 do formato do git)."""

    def __init__(self, raiz):
        self.p = subprocess.Popen(["git", "-c", "safe.directory=*", "cat-file", "--batch"], cwd=raiz, stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def ler(self, sha, tipo):
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError(f"identificador de objeto inválido: {sha!r}")
        self.p.stdin.write(sha.encode() + b"\n")
        self.p.stdin.flush()
        cab = self.p.stdout.readline().split()
        if len(cab) != 3 or cab[0].decode() != sha or cab[1].decode() != tipo:
            raise ValueError(f"objeto {sha[:12]} ausente ou não é {tipo}")
        n = int(cab[2])
        dados = self.p.stdout.read(n)
        self.p.stdout.read(1)
        if len(dados) != n or hashlib.sha1(f"{tipo} {n}\0".encode() + dados).hexdigest() != sha:
            raise ValueError(f"objeto {sha[:12]} não confere com o próprio hash (adulterado?)")
        return dados

    def fechar(self):
        try:
            self.p.stdin.close()
            self.p.wait(timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            self.p.kill()


def extrair_commit(commit, destino, raiz=None):
    """Reconstrói o commit em destino a partir dos objetos conferidos (commit → árvores → blobs). Só pastas e arquivos
    comuns (100644, 100755): link, submódulo ou nome inválido → ValueError. Devolve (árvore, [(caminho, modo, blob)])."""
    g = ObjetosGit(raiz or ROOT)
    lista = []
    try:
        c = g.ler(commit, "commit")
        primeira = c.split(b"\n", 1)[0].decode("ascii", "replace")
        if not primeira.startswith("tree "):
            raise ValueError("commit sem árvore")
        arvore_raiz = primeira[5:]

        def arvore(sha, rel, d):
            dados = g.ler(sha, "tree")
            i = 0
            while i < len(dados):
                sp = dados.index(b" ", i)
                nul = dados.index(b"\0", sp)
                modo, nome, h = dados[i:sp].decode("ascii"), os.fsdecode(dados[sp + 1:nul]), dados[nul + 1:nul + 21].hex()
                i = nul + 21
                if nome in ("", ".", "..") or "/" in nome or nome.lower() == ".git":
                    raise ValueError(f"nome inválido na árvore: {nome!r}")
                cam, alvo = rel + nome, os.path.join(d, nome)
                if modo == "40000":
                    os.mkdir(alvo, 0o755)
                    arvore(h, cam + "/", alvo)
                elif modo in ("100644", "100755"):
                    with open(alvo, "xb") as f:
                        f.write(g.ler(h, "blob"))
                    os.chmod(alvo, 0o555 if modo == "100755" else 0o444)
                    lista.append((cam, modo, h))
                else:
                    raise ValueError(f"{cam}: tipo {modo} não permitido (link simbólico ou submódulo)")
        os.mkdir(destino, 0o755)
        arvore(arvore_raiz, "", destino)
        somente_leitura_arvore(destino)
    finally:
        g.fechar()
    return arvore_raiz, sorted(lista)


def somente_leitura_arvore(raiz):
    for base, _dirs, _arqs in os.walk(raiz, topdown=False):
        os.chmod(base, 0o555)


# ------------------------------------------------------------------------------------------
# Estado-base dos guardiões (auditoria 10, A10-03)
# ------------------------------------------------------------------------------------------
# Os guardiões que descrevem "a main" (inventário, critérios do nível 1 com o hash revisado, cenários do validador
# aplicados sobre a main) liam o disco. Na Central o disco já é main + patch: o hash revisado de src/lib/geo.ts era
# comparado com o arquivo JÁ alterado e todo patch legítimo do nível 1 era reprovado. Agora, quando o objeto testado é
# um patch, esses guardiões rodam num snapshot do commit-base reconstruído dos objetos conferidos do git, num
# repositório novo cuja árvore precisa ser IGUAL à árvore do commit-base (senão: reprova). O patch continua sendo
# classificado pelo validador contra a mesma base e executado nas camadas A, B e C.
def garantir_travessia(caminho, uid):
    """A12-01: o `uid` precisa atravessar (x) cada pasta acima de `caminho`. Só o tmpfs privado DESTE executor
    (PRIVADAS, 0700 do root, visível só no namespace de montagem dele) pode ser ajustado, e só para 0711 (atravessar,
    sem listar); qualquer outra pasta sem travessia é problema, nunca é aberta. Devolve os problemas."""
    problemas = []
    atual = os.path.dirname(os.path.realpath(caminho))
    while True:
        try:
            st = os.stat(atual)
        except OSError as e:
            return [f"pasta {atual} ilegível: {e.strerror}"]
        pode = (st.st_uid == uid and st.st_mode & 0o100) or st.st_mode & 0o001
        if not pode:
            if os.path.realpath(atual) in {os.path.realpath(p) for p in PRIVADAS} and st.st_uid == 0:
                os.chmod(atual, 0o711)
            else:
                problemas.append(f"o usuário {uid} não atravessa {atual} (modo {oct(st.st_mode & 0o777)}): não é aberta")
        if atual == "/":
            return problemas
        atual = os.path.dirname(atual)


def snapshot_base(base_sha, raiz=None, dono=None):
    """{"dir", "repo", "arvore"} ou {"problemas": [...]}. dono: (uid, gid) para quem roda os guardiões (sudo).
    A12-01: com dono, a pasta do snapshot é DELE (0700: terceiros não leem nem alteram) e o caminho até ela é
    atravessável por ele (garantir_travessia); a data do commit do snapshot é a do commit-base (A12-03 usa essa data)."""
    raiz = raiz or ROOT
    out = {"problemas": []}
    if not re.fullmatch(r"[0-9a-f]{40}", base_sha or ""):
        out["problemas"].append(f"commit-base inválido: {base_sha!r}")
        return out
    d = tempfile.mkdtemp(prefix="base-", dir=base_temp())
    out["dir"], out["repo"] = d, os.path.join(d, "repo")
    try:
        arvore, _lista = extrair_commit(base_sha, out["repo"], raiz)
        for b_, dirs, _a in os.walk(out["repo"]):
            os.chmod(b_, 0o755)
        epoca, fuso = data_do_commit(base_sha, raiz)
        data = f"@{epoca} {fuso}"
        amb = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": d, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_AUTHOR_NAME": "base", "GIT_AUTHOR_EMAIL": "base@validacao.invalid", "GIT_COMMITTER_NAME": "base",
               "GIT_COMMITTER_EMAIL": "base@validacao.invalid", "GIT_AUTHOR_DATE": data, "GIT_COMMITTER_DATE": data}
        for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-q", "--no-verify", "-m", f"base {base_sha}"]):
            r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *cmd], cwd=out["repo"], env=amb,
                               capture_output=True, text=True, timeout=600)
            if r.returncode != 0:
                raise ValueError(f"git {cmd[0]} no snapshot da base falhou: {r.stderr.strip()[:200]}")
        r = subprocess.run(["git", "rev-parse", "HEAD^{tree}"], cwd=out["repo"], env=amb, capture_output=True, text=True)
        if r.stdout.strip() != arvore:
            raise ValueError(f"o snapshot da base não reproduz a árvore do commit-base ({r.stdout.strip()[:12]} ≠ {arvore[:12]})")
        out["arvore"] = arvore
        nm = os.path.join(raiz, "node_modules")
        if os.path.isdir(nm):
            os.symlink(nm, os.path.join(out["repo"], "node_modules"))   # dependências da main (instaladas antes do patch)
        else:
            nm = None
        if dono:
            for b_, dirs, arqs in os.walk(d):
                for n in [b_] + [os.path.join(b_, x) for x in dirs + arqs]:
                    os.lchown(n, *dono)
            os.chmod(d, 0o700)
            out["problemas"] += garantir_travessia(out["repo"], dono[0])
            if nm and os.path.isdir(nm):
                out["problemas"] += garantir_travessia(os.path.join(nm, "x"), dono[0])
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        out["problemas"].append(f"snapshot do commit-base não criado: {e}")
    return out


def remover_snapshot(snap):
    """Remove o snapshot e confere que sumiu. Devolve os problemas (vazio = removido)."""
    d = snap.get("dir")
    if not d:
        return []
    shutil.rmtree(d, ignore_errors=True)
    return [f"snapshot da base não removido: {d}"] if os.path.lexists(d) else []


def copiar_dependencias(origem, destino):
    """Cópia de node_modules: só pastas, arquivos comuns e links relativos que não saem de node_modules (FIFO, socket,
    dispositivo ou link para fora → ValueError). Um hardlink vira um arquivo independente. Devolve o hash da cópia."""
    h = hashlib.sha256()

    def copiar(o, d, rel):
        os.mkdir(d, 0o755)
        with os.scandir(o) as it:
            entradas = sorted(it, key=lambda e: e.name)
        for e in entradas:
            po, pd, r = e.path, os.path.join(d, e.name), f"{rel}/{e.name}" if rel else e.name
            st = os.lstat(po)
            if stat.S_ISDIR(st.st_mode):
                copiar(po, pd, r)
            elif stat.S_ISREG(st.st_mode):
                fd = os.open(po, os.O_RDONLY | os.O_NOFOLLOW)
                with os.fdopen(fd, "rb") as f, open(pd, "xb") as g:
                    dados = f.read()
                    g.write(dados)
                os.chmod(pd, 0o555 if st.st_mode & 0o111 else 0o444)
                h.update(f"f\0{r}\0{st.st_mode & 0o111 and 1}\0".encode() + hashlib.sha256(dados).digest())
            elif stat.S_ISLNK(st.st_mode):
                alvo = os.readlink(po)
                final = os.path.normpath(os.path.join(os.path.dirname(r), alvo))
                if os.path.isabs(alvo) or final == ".." or final.startswith("../"):
                    raise ValueError(f"node_modules/{r}: link para fora de node_modules ({alvo})")
                os.symlink(alvo, pd)
                h.update(f"l\0{r}\0{alvo}\0".encode())
            else:
                raise ValueError(f"node_modules/{r}: {stat.filemode(st.st_mode)} (FIFO, socket ou dispositivo não permitido)")
    copiar(origem, destino, "")
    somente_leitura_arvore(destino)
    return h.hexdigest()


def hash_dependencias(raiz):
    """O mesmo hash de copiar_dependencias, calculado sobre uma cópia já feita (conferência do fim)."""
    h = hashlib.sha256()

    def andar(d, rel):
        with os.scandir(d) as it:
            entradas = sorted(it, key=lambda e: e.name)
        for e in entradas:
            p, r = e.path, f"{rel}/{e.name}" if rel else e.name
            st = os.lstat(p)
            if stat.S_ISDIR(st.st_mode):
                andar(p, r)
            elif stat.S_ISREG(st.st_mode):
                h.update(f"f\0{r}\0{st.st_mode & 0o111 and 1}\0".encode() + hashlib.sha256(ler_bytes(p)).digest())
            elif stat.S_ISLNK(st.st_mode):
                h.update(f"l\0{r}\0{os.readlink(p)}\0".encode())
            else:
                h.update(f"x\0{r}\0".encode())
    andar(raiz, "")
    return h.hexdigest()


def sha256_arquivo(p):
    return hashlib.sha256(ler_bytes(p)).hexdigest()


def area_privada(tamanho="6g"):
    """Namespace de montagem privado do executor com um tmpfs do root (0700). Tudo que a área executa é copiado para lá.
    Devolve a pasta (e passa a ser BASE_TEMP)."""
    global BASE_TEMP
    os.unshare(os.CLONE_NEWNS)
    area.montar(None, "/", None, area.MS_REC | area.MS_PRIVATE)
    # A12-10: o nome diz quem criou (PID e início do processo, para reconhecer PID reaproveitado): é o que permite à
    # limpeza de órfãs saber que o dono morreu sem depender de um trap (SIGKILL não roda nenhum)
    # A12-05/A12-10 (13ª etapa): o ponto de montagem fica em /run (do root, 0755), não em /opt: no runner hospedado
    # /opt é 0777 sem sticky, então qualquer usuário renomearia a pasta e poria outra no lugar do caminho
    problema = caminho_confiavel(BASE_PRIVADA)
    if problema:
        raise area.Falha(f"pasta-base da área privada fora de caminho confiável: {problema}")
    d = os.path.join(BASE_PRIVADA, f"nexo-privado-{os.getpid()}-{inicio_do_processo(os.getpid())}-{os.urandom(4).hex()}")
    os.mkdir(d, 0o700)
    PRIVADAS.append(d)
    area.tmpfs(d, f"size={tamanho},mode=0700")
    BASE_TEMP = d
    return d


PRIVADAS = []
BASE_PRIVADA = "/run"
RX_PRIVADA = re.compile(r"nexo-privado-([0-9]+)-([0-9]+)-[0-9a-f]{8}")
RX_TRABALHO = re.compile(r"nexo-trabalho-([0-9]+)-([0-9]+)-[0-9a-f]{8}")


def inicio_do_processo(pid):
    """Campo 22 de /proc/<pid>/stat (início, em tiques desde o boot), ou None se o processo não existe."""
    try:
        return int(ler_texto(f"/proc/{pid}/stat").rsplit(")", 1)[1].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def limpar_privadas_orfas(base=None):
    """A12-10: remove pontos de montagem <BASE_PRIVADA>/nexo-privado-<pid>-<início>-<8 hex> deixados por executores que morreram sem
    limpar (SIGKILL, OOM, queda do runner). Idempotente e conservadora: só remove o que tem o formato do nome, é pasta
    comum (não link) do root com modo 0700, não é ponto de montagem aqui, está VAZIA e cujo dono (PID com o mesmo
    início) já não existe. Uma pasta de outra execução viva nunca é tocada: no host ela é só o ponto de montagem vazio,
    e um rmdir nela soltaria o tmpfs da outra execução. Devolve (removidas, mantidas com o motivo)."""
    base = base or BASE_PRIVADA
    removidas, mantidas = [], []
    try:
        nomes = sorted(os.listdir(base))
    except OSError as e:
        return [], [(base, f"ilegível: {e.strerror}")]
    for n in nomes:
        if not n.startswith("nexo-privado-"):
            continue
        d = os.path.join(base, n)
        m = RX_PRIVADA.fullmatch(n)
        if not m:
            mantidas.append((d, "nome sem identidade do dono (formato antigo ou alheio): não removida"))
            continue
        try:
            st = os.lstat(d)
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(st.st_mode):
            mantidas.append((d, "não é pasta comum (link ou arquivo): não removida"))
            continue
        if st.st_uid != 0 or stat.S_IMODE(st.st_mode) != 0o700:
            mantidas.append((d, f"dono/modo inesperados (uid {st.st_uid}, {oct(stat.S_IMODE(st.st_mode))}): não removida"))
            continue
        pid, inicio = int(m.group(1)), int(m.group(2))
        if inicio_do_processo(pid) == inicio:
            mantidas.append((d, f"o dono (PID {pid}) está vivo"))
            continue
        if os.path.ismount(d):
            mantidas.append((d, "ainda é ponto de montagem neste namespace"))
            continue
        try:
            os.rmdir(d)   # só pasta vazia: nada de remoção recursiva do que alguém deixou dentro
            removidas.append(d)
        except FileNotFoundError:
            pass
        except OSError as e:
            mantidas.append((d, f"não removida: {e.strerror}"))
    # A13-02: pastas de trabalho do root (base_temp) de processos mortos. Mesmas exigências de identidade; como o
    # conteúdo é só do processo morto, a remoção é recursiva, mas nunca atravessa link nem algo montado dentro dela
    try:
        montados = [l.split()[4] for l in ler_texto("/proc/self/mountinfo").splitlines()]
    except OSError:
        montados = None
    for n in nomes:
        m = RX_TRABALHO.fullmatch(n)
        if not m:
            continue
        d = os.path.join(base, n)
        try:
            st = os.lstat(d)
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or stat.S_IMODE(st.st_mode) not in (0o700, 0o711):
            mantidas.append((d, "pasta de trabalho com tipo, dono ou modo inesperados: não removida"))
            continue
        pid, inicio = int(m.group(1)), int(m.group(2))
        if inicio_do_processo(pid) == inicio:
            mantidas.append((d, f"o dono (PID {pid}) está vivo"))
            continue
        if montados is None or any(x == d or x.startswith(d + "/") for x in montados):
            mantidas.append((d, "há montagem dentro da pasta de trabalho (ou mountinfo ilegível): não removida"))
            continue
        shutil.rmtree(d, ignore_errors=True)   # rmtree do Python não segue links
        (mantidas.append((d, "não removida por completo")) if os.path.lexists(d) else removidas.append(d))
    return removidas, mantidas


def base_temp():
    """Pasta-base das pastas temporárias (A13-02). No modo isolado, o tmpfs privado; como root fora dele, uma pasta
    /run/nexo-trabalho-<pid>-<início>-<8 hex> (0711, do root, base conferida por caminho_confiavel), criada uma vez por
    processo e removida no fim dele (ou pela limpeza de órfãs, se o processo morrer sem limpar); sem root, o temp do
    usuário."""
    if BASE_TEMP:
        return BASE_TEMP
    if os.geteuid() != 0:
        return tempfile.gettempdir()
    if _TRABALHO and _TRABALHO[0][1] == os.getpid() and os.path.isdir(_TRABALHO[0][0]):
        return _TRABALHO[0][0]
    problema = caminho_confiavel(BASE_PRIVADA)
    if problema:
        raise RuntimeError(f"pasta-base de trabalho fora de caminho confiável: {problema}")
    d = os.path.join(BASE_PRIVADA, f"nexo-trabalho-{os.getpid()}-{inicio_do_processo(os.getpid())}-{os.urandom(4).hex()}")
    # 0711: só atravessar (sem listar), como o tmpfs privado (A12-01): cada pasta dentro é criada 0700 por mkdtemp, e só
    # as que um teste abre de propósito para o usuário sem privilégio ou do sudo ficam alcançáveis por ele
    os.mkdir(d, 0o700)
    os.chmod(d, 0o711)
    st = os.lstat(d)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or stat.S_IMODE(st.st_mode) != 0o711:
        raise RuntimeError(f"pasta de trabalho {d} sem dono/modo esperados")
    _TRABALHO[:] = [(d, os.getpid())]
    return d


def _remover_trabalho():
    # só o processo que criou remove (um filho do fork que termine normalmente não apaga a pasta do pai)
    if _TRABALHO and _TRABALHO[0][1] == os.getpid():
        shutil.rmtree(_TRABALHO[0][0], ignore_errors=True)
        _TRABALHO.clear()


__import__("atexit").register(_remover_trabalho)


def encerrar_area_privada():
    """Desmonta o tmpfs privado (tudo que estava nele some) e remove o ponto de montagem do host (auditoria 9, A9-08).
    Devolve os problemas (vazia = limpo)."""
    global BASE_TEMP
    problemas = []
    while PRIVADAS:
        d = PRIVADAS.pop()
        if os.path.ismount(d) and area.libc.umount2(os.fsencode(d), area.MNT_DETACH) != 0:
            problemas.append(f"tmpfs privado {d} não desmontou")
            continue
        try:
            os.rmdir(d)
        except FileNotFoundError:
            pass
        except OSError as e:
            problemas.append(f"pasta {d} não removida: {e.strerror}")
    BASE_TEMP = None
    return problemas


def criar_copia(commit, raiz=None, node_modules=None, reinstalar=False, node_sem_verificacao=False, node_tarball=None):
    """A cópia imutável que a área executa: {"repo", "node_modules", "node", "commit", "arvore", "lista", "dependencias",
    "node_hash", ...} ou {"problemas": [...]}. raiz: o checkout (padrão ROOT).
    reinstalar (auditoria 9, o padrão do executor): node do tarball oficial conferido e node_modules reinstalado do
    lockfile da cópia. Sem reinstalar (só testes): node_modules copiado de node_modules (ou do checkout) e o node do host."""
    raiz = raiz or ROOT
    base = tempfile.mkdtemp(prefix="copia-", dir=base_temp())
    os.chmod(base, 0o700)
    out = {"base": base, "repo": os.path.join(base, "repo"), "node_modules": os.path.join(base, "node_modules"), "node": os.path.join(base, "node"),
           "commit": commit, "problemas": []}
    try:
        out["arvore"], out["lista"] = extrair_commit(commit, out["repo"], raiz)
        for d in ("node_modules", "tests"):
            alvo = os.path.join(out["repo"], d)
            if not os.path.isdir(alvo):
                os.chmod(out["repo"], 0o755)
                os.mkdir(alvo, 0o555)
        somente_leitura_arvore(out["repo"])
        if reinstalar:
            out["node_info"], p = node_verificado(base, node_sem_verificacao, node_tarball)
            out["problemas"] += p
            if not p:
                deps, out["dep_info"], p = instalar_dependencias(base, out["repo"], out["node"])
                out["problemas"] += p
                out["node_modules"] = os.path.join(deps, "node_modules")
                out["dependencias"] = out["dep_info"].get("dependencias")
            if not out["problemas"]:
                out["node_hash"] = sha256_arquivo(os.path.join(out["node"], "bin", "node"))
            return out
        out["dependencias"] = copiar_dependencias(node_modules or os.path.join(raiz, "node_modules"), out["node_modules"])
        node = os.path.realpath(shutil.which("node") or "")
        os.makedirs(os.path.join(out["node"], "bin"), 0o755)
        shutil.copyfile(node, os.path.join(out["node"], "bin", "node"))
        os.chmod(os.path.join(out["node"], "bin", "node"), 0o555)
        out["node_hash"] = sha256_arquivo(os.path.join(out["node"], "bin", "node"))
        somente_leitura_arvore(out["node"])
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        out["problemas"].append(f"cópia imutável não criada: {e}")
    return out


def conferir_copia_imutavel(copia):
    """A cópia continua sendo exatamente o commit, as dependências e o node registrados? Lista os problemas."""
    problemas = []
    lista = [(c, m, b) for c, m, b in conteudo_em_disco(copia["repo"])]
    if lista != copia["lista"]:
        problemas.append("a cópia imutável do commit mudou durante a execução: " + ", ".join(diferencas_conteudo(lista, copia["lista"])[:8]))
    if hash_dependencias(copia["node_modules"]) != copia["dependencias"]:
        problemas.append("a cópia de node_modules mudou durante a execução")
    if sha256_arquivo(os.path.join(copia["node"], "bin", "node")) != copia["node_hash"]:
        problemas.append("a cópia do node mudou durante a execução")
    return problemas


# ------------------------------------------------------------------------------------------
# Identidade do objeto testado (auditoria 9, A9-01 e A9-04)
# ------------------------------------------------------------------------------------------
# O executor testa o commit em HEAD. Sem uma identidade esperada, qualquer `git checkout` anterior trocava o objeto
# testado (e a evidência citava esse outro commit). Agora a CI passa, por argumento (o sudo do runner descarta o
# ambiente), o que precisa estar em HEAD, e o executor confere pelos objetos do git (cada um conferido pelo hash):
#   --esperado-pr HEAD_SHA     PR: HEAD é o merge de teste com pais [main confiável, HEAD_SHA] e a árvore dele é
#                              exatamente a do merge recalculado (git merge-tree);
#   --esperado-commit SHA      push: HEAD é SHA;
#   --esperado-patch ARQ --esperado-patch-sha256 H
#                              Central: o patch (ARQ, com o sha256 que o validador registrou) foi commitado num commit
#                              temporário cujo único pai é a main confiável, e a árvore dele é exatamente a da main
#                              com o patch aplicado (recalculada num índice próprio).
# Na CI, uma das três é obrigatória.
def data_do_commit(commit, raiz=None):
    """Data do committer (época, fuso) do commit, lida do objeto conferido pelo hash."""
    g = ObjetosGit(raiz or ROOT)
    try:
        dados = g.ler(commit, "commit").decode("utf-8", "replace")
    finally:
        g.fechar()
    for l in dados.split("\n\n", 1)[0].splitlines():
        m = re.match(r"committer .* (\d+) ([+-]\d{4})$", l)
        if m:
            return int(m.group(1)), m.group(2)
    raise ValueError("commit sem committer")


def ler_commit(commit, raiz=None):
    """(árvore, [pais]) do commit, lidos do objeto conferido pelo hash."""
    g = ObjetosGit(raiz or ROOT)
    try:
        dados = g.ler(commit, "commit").decode("utf-8", "replace")
    finally:
        g.fechar()
    cab = dados.split("\n\n", 1)[0].splitlines()
    arvores = [l[5:] for l in cab if l.startswith("tree ")]
    pais = [l[7:] for l in cab if l.startswith("parent ")]
    if len(arvores) != 1:
        raise ValueError("commit sem árvore")
    return arvores[0], pais


def git_saida(args, raiz=None, env=None, entrada=None):
    r = subprocess.run(["git", "-c", "safe.directory=*", "-c", "core.hooksPath=/dev/null", *args], cwd=raiz or ROOT, capture_output=True,
                       text=True, env=env, input=entrada, timeout=300)
    if r.returncode != 0:
        raise ValueError(f"git {args[0]}: {(r.stderr or r.stdout).strip()[:200]}")
    return r.stdout.strip()


def bytecode_no_checkout(raiz=None):
    """29ª etapa (A28-05): __pycache__ e .pyc/.pyo no checkout (fora de .git e node_modules), sem seguir links."""
    raiz = raiz or ROOT
    achados = set()
    for dp, ds, fs in os.walk(raiz, followlinks=False):
        rel = os.path.relpath(dp, raiz)
        if rel.split(os.sep)[0] in (".git", "node_modules"):
            ds[:] = []
            continue
        for d in ds:
            if d == "__pycache__":
                achados.add(os.path.join(rel, d))
        for f in fs:
            if f.endswith((".pyc", ".pyo")):
                achados.add(os.path.join(rel, f))
    return achados


def pasta_de_objetos(raiz=None):
    """A pasta de objetos do repositório (git-common-dir/objects), resolvida."""
    comum = git_saida(["rev-parse", "--git-common-dir"], raiz)
    return os.path.realpath(os.path.join(raiz or ROOT, comum, "objects"))


RX_PASTA_OBJ = re.compile(r"[0-9a-f]{2}")
RX_ARQ_OBJ = re.compile(r"[0-9a-f]{38}")
O_PASTA = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
LIMITE_OBJETO = 64 * 1024 * 1024   # objeto solto maior que isso não é devolvido (falha fechada)


def identidade_de(st):
    """O que identifica uma entrada entre o levantamento e a alteração: dispositivo, inode, tipo, dono, vínculos e
    tamanho (este só para arquivo comum: o tamanho de uma pasta muda quando o git grava nela)."""
    return (st.st_dev, st.st_ino, stat.S_IFMT(st.st_mode), st.st_uid, st.st_nlink, st.st_size if stat.S_ISREG(st.st_mode) else 0)


def abrir_pasta_sem_links(caminho):
    """Abre uma pasta componente a componente a partir de /, sem seguir link simbólico em NENHUM componente
    (O_NOFOLLOW em cada nível, relativo ao descritor do nível anterior). Devolve o descritor."""
    if not os.path.isabs(caminho):
        raise OSError(f"caminho não absoluto: {caminho}")
    fd = os.open("/", O_PASTA)
    try:
        for parte in [p for p in caminho.split("/") if p]:
            if parte in (".", ".."):
                raise OSError(f"componente não permitido em {caminho}: {parte}")
            novo = os.open(parte, O_PASTA, dir_fd=fd)
            os.close(fd)
            fd = novo
        return fd
    except BaseException:
        os.close(fd)
        raise


def levantar_objetos(fd_obj):
    """Levantamento da pasta de objetos JÁ ABERTA: identidade de cada pasta xx/ e de toda entrada com dono root (no
    primeiro nível, qualquer nome; dentro das pastas xx/, qualquer nome). Nada é seguido: lstat relativo a descritores,
    e cada pasta xx/ é aberta com O_NOFOLLOW e conferida (dispositivo e inode) com o que a listagem mostrou."""
    pastas, root = {}, {}
    for e in os.scandir(fd_obj):
        st = os.stat(e.name, dir_fd=fd_obj, follow_symlinks=False)
        if st.st_uid == 0:
            root[e.name] = identidade_de(st)
        if not (RX_PASTA_OBJ.fullmatch(e.name) and stat.S_ISDIR(st.st_mode)):
            continue
        pastas[e.name] = identidade_de(st)
        fd = os.open(e.name, O_PASTA, dir_fd=fd_obj)
        try:
            sf = os.fstat(fd)
            if (sf.st_dev, sf.st_ino) != (st.st_dev, st.st_ino):
                raise OSError(f"a pasta {e.name} mudou durante o levantamento")
            for f in os.scandir(fd):
                sx = os.stat(f.name, dir_fd=fd, follow_symlinks=False)
                if sx.st_uid == 0:
                    root[e.name + "/" + f.name] = identidade_de(sx)
        finally:
            os.close(fd)
    return pastas, root


def objetos_do_root(objetos):
    """{caminho relativo: identidade} das entradas com dono root na pasta de objetos (aberta sem seguir links)."""
    fd = abrir_pasta_sem_links(objetos)
    try:
        return levantar_objetos(fd)[1]
    finally:
        os.close(fd)


def conferir_objeto_solto(fd, nome_hex):
    """O conteúdo do arquivo aberto precisa ser um objeto solto do git cujo SHA-1 é o próprio nome (xx + 38 hex)."""
    import zlib
    dados = b""
    while True:
        bloco = os.read(fd, 1 << 20)
        if not bloco:
            break
        dados += bloco
        if len(dados) > LIMITE_OBJETO:
            return "objeto maior que o limite"
    d = zlib.decompressobj()
    try:
        bruto = d.decompress(dados, LIMITE_OBJETO + 1024)
    except zlib.error as e:
        return f"não é objeto do git ({e})"
    if not d.eof or d.unconsumed_tail or len(bruto) > LIMITE_OBJETO + 1024:
        return "não é objeto do git (conteúdo incompleto ou grande demais)"
    m = re.match(rb"(blob|tree|commit|tag) (\d+)\x00", bruto)
    if not m or int(m.group(2)) != len(bruto) - m.end():
        return "não é objeto do git (cabeçalho inválido)"
    if hashlib.sha1(bruto).hexdigest() != nome_hex:
        return "o SHA-1 do conteúdo não é o nome do objeto"
    return None


def devolver_objetos_ao_usuario(objetos, antes, dono, _teste_antes_de_abrir=None, _teste_depois_de_conferir=None):
    """27ª etapa (3b), refeita na 28ª (A27-01, corrida entre conferir e alterar).

    O autoteste roda como root e suas suítes gravam objetos soltos em .git/objects; num runner novo as pastas xx/ nascem
    do root e a camada 4 (usuário do runner) não grava nelas. Aqui o que o root criou DURANTE o autoteste volta ao
    usuário do sudo, sem janela entre conferir e alterar:

    1. a pasta de objetos é aberta componente a componente sem seguir links, e tudo o mais é relativo a descritores;
    2. levantamento: identidade (dispositivo, inode, tipo, dono, vínculos, tamanho) das pastas xx/ e de toda entrada
       do root; o que já existia antes do autoteste (mesmo dispositivo e inode em `antes`) fica de fora, intocado;
    3. elegível é só pasta xx/ e arquivo comum xx/<38 hex> com um único vínculo; qualquer outra entrada nova do root é
       problema e NADA é alterado;
    4. fase de conferência: cada pasta é aberta com O_NOFOLLOW|O_DIRECTORY e cada arquivo com O_PATH|O_NOFOLLOW (sem
       efeito ao abrir); o descritor precisa ter a MESMA identidade do levantamento; o arquivo é reaberto pelo próprio
       descritor (/proc/self/fd) só para leitura e o conteúdo precisa ser um objeto do git cujo SHA-1 é o nome. Uma
       divergência em qualquer entrada fecha tudo e nada é alterado;
    5. só então fchown nos descritores já conferidos (arquivos antes das pastas). Uma troca de caminho depois da fase 4
       não muda o alvo: o fchown age sobre o inode conferido, nunca sobre um caminho resolvido de novo.

    Nunca muda permissões, só o dono, para o usuário que já é dono do checkout. Devolve (quantidade, problemas)."""
    problemas = []
    try:
        fd_obj = abrir_pasta_sem_links(objetos)
    except OSError as e:
        return 0, [f"pasta de objetos não abre sem seguir links: {e}"]
    abertos = []
    try:
        try:
            pastas, root = levantar_objetos(fd_obj)
        except OSError as e:
            return 0, [f"levantamento: {e}"]
        ja = {(i[0], i[1]) for i in (antes or {}).values()}
        novos = {rel: i for rel, i in root.items() if (i[0], i[1]) not in ja}
        dirs_novas, arqs = [], []
        for rel, i in sorted(novos.items()):
            partes = rel.split("/")
            if len(partes) == 1 and i[2] == stat.S_IFDIR and RX_PASTA_OBJ.fullmatch(partes[0]):
                dirs_novas.append(rel)
            elif (len(partes) == 2 and partes[0] in pastas and i[2] == stat.S_IFREG and RX_ARQ_OBJ.fullmatch(partes[1])
                  and i[4] == 1):
                arqs.append(rel)
            else:
                problemas.append(f"entrada inesperada do root em .git/objects (não alterada): {rel} (tipo {oct(i[2])}, vínculos {i[4]})")
        if problemas:
            return 0, problemas
        if not dirs_novas and not arqs:
            return 0, []
        import resource
        mole, duro = resource.getrlimit(resource.RLIMIT_NOFILE)
        precisa = len(arqs) + len(dirs_novas) + 64
        if precisa > mole:
            if duro != resource.RLIM_INFINITY and precisa > duro:
                return 0, [f"objetos demais para conferir de uma vez ({len(arqs)}): nada alterado"]
            resource.setrlimit(resource.RLIMIT_NOFILE, (min(duro, max(precisa, mole)) if duro != resource.RLIM_INFINITY else precisa, duro))
        if _teste_antes_de_abrir:
            _teste_antes_de_abrir()
        # fase de conferência: tudo aberto e conferido antes de qualquer alteração
        fds_pasta = {}
        for nome in sorted({r.split("/")[0] for r in arqs} | set(dirs_novas)):
            try:
                fd = os.open(nome, O_PASTA, dir_fd=fd_obj)
            except OSError as e:
                problemas.append(f"pasta {nome} não abre sem seguir links: {e}")
                continue
            abertos.append(fd)
            fds_pasta[nome] = fd
            if identidade_de(os.fstat(fd))[:4] != pastas[nome][:4]:
                problemas.append(f"a pasta {nome} não é a do levantamento (trocada): nada alterado")
        alvos_arq = []
        for rel in arqs:
            if problemas:
                break
            pasta, nome = rel.split("/")
            try:
                pfd = os.open(nome, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fds_pasta[pasta])
            except OSError as e:
                problemas.append(f"{rel} não abre sem seguir links: {e}")
                break
            try:
                if identidade_de(os.fstat(pfd)) != novos[rel]:
                    problemas.append(f"{rel} não é o do levantamento (trocado ou com outro vínculo): nada alterado")
                    break
                rfd = os.open(f"/proc/self/fd/{pfd}", os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC)
            finally:
                os.close(pfd)
            abertos.append(rfd)
            sr = os.fstat(rfd)
            if identidade_de(sr) != novos[rel]:
                problemas.append(f"{rel} mudou ao ser reaberto: nada alterado")
                break
            erro = conferir_objeto_solto(rfd, pasta + nome)
            if erro:
                problemas.append(f"{rel}: {erro}: nada alterado")
                break
            alvos_arq.append(rfd)
        if problemas:
            return 0, problemas
        if _teste_depois_de_conferir:
            _teste_depois_de_conferir()
        # alteração: só sobre os descritores conferidos (arquivos antes das pastas)
        for fd in alvos_arq:
            os.fchown(fd, *dono)
        for nome in dirs_novas:
            os.fchown(fds_pasta[nome], *dono)
        n = len(alvos_arq) + len(dirs_novas)
    finally:
        for fd in abertos:
            os.close(fd)
        os.close(fd_obj)
    try:
        sobra = {r: i for r, i in objetos_do_root(objetos).items() if (i[0], i[1]) not in ja}
    except OSError as e:
        return n, [f"conferência final: {e}"]
    if sobra:
        problemas.append(f"continuam com dono root: {sorted(sobra)[:5]}")
    return n, problemas


def conferir_identidade(esperado, confiavel, raiz=None):
    """Confere que HEAD é exatamente o objeto esperado. esperado: {"tipo": "pr"|"commit"|"patch", ...}.
    Devolve (registro, problemas)."""
    raiz = raiz or ROOT
    reg = {"tipo": (esperado or {}).get("tipo") or "não informado", "base": confiavel or ""}
    problemas = []
    try:
        commit = git_saida(["rev-parse", "--verify", "HEAD^{commit}"], raiz)
        arvore, pais = ler_commit(commit, raiz)
        reg.update({"commit": commit, "arvore": arvore, "pais": pais})
        tipo = reg["tipo"]
        if tipo == "commit":
            reg["esperado"] = esperado["sha"]
            if commit != esperado["sha"]:
                problemas.append(f"HEAD é {commit[:12]}, não o commit esperado {esperado['sha'][:12]}")
        elif tipo == "pr":
            reg["esperado"] = esperado["head"]
            if pais != [confiavel, esperado["head"]]:
                problemas.append(f"HEAD não é o merge de teste [main {str(confiavel)[:12]}, PR {esperado['head'][:12]}]: pais {[p[:12] for p in pais]}")
            else:
                calc = git_saida(["merge-tree", "--write-tree", confiavel, esperado["head"]], raiz).splitlines()[0]
                reg["arvore_esperada"] = calc
                if calc != arvore:
                    problemas.append(f"a árvore de HEAD ({arvore[:12]}) não é a do merge recalculado ({calc[:12]})")
        elif tipo == "patch":
            dados = ler_bytes(esperado["arquivo"])
            h = hashlib.sha256(dados).hexdigest()
            reg.update({"esperado": esperado["sha256"], "patch_sha256": h})
            if h != esperado["sha256"]:
                problemas.append("o patch não tem o sha256 registrado pelo validador")
            elif pais != [confiavel]:
                problemas.append(f"o commit do patch não tem a main confiável como único pai: {[p[:12] for p in pais]}")
            else:
                d = tempfile.mkdtemp(prefix="indice-", dir=base_temp())
                try:
                    env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, "GIT_INDEX_FILE": os.path.join(d, "indice")}
                    git_saida(["read-tree", confiavel], raiz, env=env)
                    git_saida(["apply", "--cached", "-"], raiz, env=env, entrada=dados.decode("utf-8", "surrogateescape"))
                    calc = git_saida(["write-tree"], raiz, env=env)
                finally:
                    shutil.rmtree(d, ignore_errors=True)
                reg["arvore_esperada"] = calc
                if calc != arvore:
                    problemas.append(f"a árvore de HEAD ({arvore[:12]}) não é a da main com o patch aplicado ({calc[:12]})")
        elif em_runner() or os.environ.get("GITHUB_ACTIONS") == "true":
            problemas.append("na CI a identidade esperada do objeto testado é obrigatória (--esperado-pr, --esperado-commit ou --esperado-patch)")
        else:
            reg["aviso"] = "fora da CI, sem identidade esperada: o commit em HEAD é registrado, não conferido"
    except (OSError, ValueError, subprocess.SubprocessError, KeyError) as e:
        problemas.append(f"identidade do objeto testado não pôde ser conferida: {e}")
    return reg, problemas


# ------------------------------------------------------------------------------------------
# Node e dependências conferidos contra referências (auditoria 9, A9-04)
# ------------------------------------------------------------------------------------------
# Antes, node_modules e o node eram copiados do runner (graváveis pelo usuário do runner) e o hash só era registrado.
# Agora:
#   - o node vem do tarball OFICIAL (nodejs.org, por TLS), conferido contra o SHASUMS256.txt oficial e contra o sha256
#     fixado em .github/ops/node-referencia.json; o node e o npm do runner não são usados na área;
#   - node_modules é REINSTALADO a partir do package-lock.json da cópia do commit (`npm ci --ignore-scripts --offline`,
#     com o npm do tarball oficial): o npm confere o sha512 de cada pacote contra o lockfile; nenhum script de
#     instalação roda; depois, cada pacote instalado é conferido contra o lockfile (nome, versão, nada a mais).
REFERENCIA_NODE = os.path.join(AQUI, "node-referencia.json")
NODE_ARQ = {"x86_64": "linux-x64", "aarch64": "linux-arm64"}


def baixar(url, destino, limite=200 * 1024 * 1024):
    import urllib.request
    with urllib.request.urlopen(url, timeout=120) as r, open(destino, "wb") as f:
        total = 0
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            total += len(b)
            if total > limite:
                raise ValueError(f"{url}: maior que o limite")
            f.write(b)


def node_verificado(base, sem_verificacao=False, tarball=None):
    """Instala em base/node o node e o npm do tarball oficial conferido. Devolve (registro, problemas)."""
    import platform
    import tarfile
    ref = json.loads(ler_texto(REFERENCIA_NODE, encoding="utf-8"))
    arq = NODE_ARQ.get(platform.machine())
    reg = {"versao": ref["versao"], "verificado": False}
    destino = os.path.join(base, "node")
    try:
        if not arq:
            raise ValueError(f"arquitetura sem node de referência: {platform.machine()}")
        nome = f"node-v{ref['versao']}-{arq}.tar.xz"
        fixado = ref.get("sha256", {}).get(arq, "")
        reg["arquivo"] = nome
        tb = tarball or os.path.join(base, nome)
        if not tarball:
            url = f"https://nodejs.org/dist/v{ref['versao']}"
            somas = os.path.join(base, "SHASUMS256.txt")
            baixar(f"{url}/SHASUMS256.txt", somas, 1 << 20)
            oficial = next((l.split()[0] for l in ler_texto(somas, encoding="utf-8").splitlines() if l.split()[-1:] == [nome]), "")
            if not re.fullmatch(r"[0-9a-f]{64}", oficial):
                raise ValueError(f"{nome} não está no SHASUMS256.txt oficial")
            if not fixado and (os.environ.get("GITHUB_ACTIONS") == "true" or em_runner()):
                raise ValueError(f"sem sha256 fixado no repositório para {arq} (obrigatório na CI)")
            if fixado and oficial != fixado:
                raise ValueError("o SHASUMS256.txt oficial não bate com o sha256 fixado no repositório")
            baixar(f"{url}/{nome}", tb)
            fixado = fixado or oficial
            reg["fonte"] = "nodejs.org (TLS) e sha256 " + ("fixado no repositório" if ref.get("sha256", {}).get(arq) else "do SHASUMS256.txt oficial (não fixado)")
        h = sha256_arquivo(tb)
        reg["sha256_tarball"] = h
        if h != fixado:
            raise ValueError(f"tarball do node com sha256 {h[:16]}, esperado {fixado[:16]}")
        prefixo = f"node-v{ref['versao']}-{arq}/"
        os.makedirs(destino, 0o755)
        with tarfile.open(tb) as t:
            membros = [m for m in t.getmembers() if m.name == prefixo + "bin/node" or m.name.startswith(prefixo + "lib/node_modules/npm/")]
            for m in membros:
                m.name = m.name[len(prefixo):]
            t.extractall(destino, members=membros, filter="data")
        # os links bin/npm e bin/npx do tarball oficial (o PATH do executor como root só tem o node conferido)
        for b_ in ("npm", "npx"):
            alvo = os.path.join(destino, "lib", "node_modules", "npm", "bin", f"{b_}-cli.js")
            if os.path.isfile(alvo) and not os.path.lexists(os.path.join(destino, "bin", b_)):
                os.symlink(f"../lib/node_modules/npm/bin/{b_}-cli.js", os.path.join(destino, "bin", b_))
        # A12-05: a árvore extraída fica do root e sem escrita de grupo/outros, qualquer que seja o umask do processo e
        # as pastas intermediárias que o tarfile criou (só assim ela passa por caminho_confiavel e entra no PATH)
        if os.geteuid() == 0:
            for b_, dirs, arqs in os.walk(destino):
                for c in [b_] + [os.path.join(b_, n) for n in dirs + arqs]:
                    os.lchown(c, 0, 0)
                    if not os.path.islink(c):
                        os.chmod(c, stat.S_IMODE(os.lstat(c).st_mode) & ~0o022)
        reg["sha256_node"] = sha256_arquivo(os.path.join(destino, "bin", "node"))
        binario = ref.get("sha256_binario", {}).get(arq, "")
        if binario and reg["sha256_node"] != binario:
            raise ValueError(f"bin/node do tarball ({reg['sha256_node'][:16]}) diferente do sha256 do binário fixado ({binario[:16]})")
        reg["verificado"] = True
        if not tarball:
            os.remove(tb)
    except (OSError, ValueError, KeyError, tarfile.TarError) as e:
        if not sem_verificacao:
            return reg, [f"node de referência não obtido ou não confere: {e}"]
        # só fora da CI (main() recusa a opção na CI): node e npm do host, registrados como NÃO verificados
        shutil.rmtree(destino, ignore_errors=True)
        os.makedirs(os.path.join(destino, "bin"), 0o755)
        shutil.copyfile(os.path.realpath(shutil.which("node")), os.path.join(destino, "bin", "node"))
        os.chmod(os.path.join(destino, "bin", "node"), 0o555)
        npm = os.path.dirname(os.path.dirname(os.path.realpath(shutil.which("npm"))))
        shutil.copytree(npm, os.path.join(destino, "lib", "node_modules", "npm"), symlinks=True)
        reg.update({"verificado": False, "motivo": f"--node-sem-verificacao (fora da CI): {e}",
                    "sha256_node": sha256_arquivo(os.path.join(destino, "bin", "node"))})
    somente_leitura_arvore(destino)
    return reg, []


def _arvore_conferida(raiz):
    """{caminho relativo: ("arquivo", sha256, executável) | ("link", destino) | ("pasta",)} sem seguir links."""
    out = {}
    for b_, dirs, arqs in os.walk(raiz, followlinks=False):
        for n in dirs + arqs:
            c = os.path.join(b_, n)
            rel = os.path.relpath(c, raiz)
            st = os.lstat(c)
            if stat.S_ISLNK(st.st_mode):
                out[rel] = ("link", os.readlink(c))
            elif stat.S_ISDIR(st.st_mode):
                out[rel] = ("pasta",)
            elif stat.S_ISREG(st.st_mode):
                out[rel] = ("arquivo", sha256_arquivo(c), bool(st.st_mode & 0o111))
            else:
                out[rel] = ("especial",)
    return out


def conferir_node_host(tarball=None, node=None):
    """A10-11: compara o node e o npm do host (o que setup-node pôs no PATH) com o tarball oficial, baixado e conferido
    (SHASUMS256.txt por TLS + sha256 fixado). Binário, versão, cada arquivo do npm e os links bin/npm e bin/npx.
    {"ok", "problemas", ...}."""
    base = tempfile.mkdtemp(prefix="node-host-")
    out = {"modo": "conferir-node-host", "camadas": [], "ok": True, "problemas": []}
    try:
        reg, problemas = node_verificado(base, tarball=tarball)
        out["referencia"] = reg
        if not problemas:
            host = os.path.realpath(node or shutil.which("node") or "")
            prefixo = os.path.dirname(os.path.dirname(host))
            out["node"] = host
            ref = os.path.join(base, "node")
            if not os.path.isfile(host):
                problemas.append("node do host não encontrado no PATH")
            else:
                out["sha256_node"] = sha256_arquivo(host)
                if out["sha256_node"] != reg.get("sha256_node"):
                    problemas.append(f"binário do node do host ({out['sha256_node'][:16]}) diferente do oficial ({reg.get('sha256_node', '')[:16]})")
                v = subprocess.run([host, "--version"], capture_output=True, text=True, timeout=60).stdout.strip()
                if v != f"v{reg['versao']}":
                    problemas.append(f"versão do node do host {v!r}, esperada v{reg['versao']}")
                a_ref = _arvore_conferida(os.path.join(ref, "lib", "node_modules", "npm"))
                a_host = _arvore_conferida(os.path.join(prefixo, "lib", "node_modules", "npm"))
                out["npm_arquivos"] = sum(1 for x in a_ref.values() if x[0] == "arquivo")
                # o que importa é o conteúdo (tipo, sha256, destino do link); o bit de execução varia com a forma de
                # extração do setup-node e é registrado à parte, sem reprovar (um .js roda pelo node, não pelo bit)
                so = lambda x: x[:2] if x and x[0] == "arquivo" else x
                faltam = sorted(set(a_ref) - set(a_host))
                sobram = sorted(set(a_host) - set(a_ref))
                conteudo = sorted(k for k in set(a_ref) & set(a_host) if so(a_ref[k]) != so(a_host[k]))
                out["npm_bit_execucao_diferente"] = sum(1 for k in set(a_ref) & set(a_host) if so(a_ref[k]) == so(a_host[k]) and a_ref[k] != a_host[k])
                if faltam or sobram or conteudo:
                    problemas.append(f"npm do host diferente do oficial: {len(conteudo)} com outro conteúdo {conteudo[:4]}, {len(faltam)} ausente(s) "
                                     f"{faltam[:4]}, {len(sobram)} a mais {sobram[:4]}")
                for b_ in ("npm", "npx"):
                    w = os.path.realpath(os.path.join(prefixo, "bin", b_))
                    if not w.startswith(os.path.join(prefixo, "lib", "node_modules", "npm") + os.sep):
                        problemas.append(f"bin/{b_} do host aponta para fora do npm conferido: {w}")
                    if os.path.realpath(shutil.which(b_) or "") != w:
                        problemas.append(f"o {b_} do PATH não é o do node conferido")
        out["problemas"] = problemas
        registrar(out, {"camada": "node e npm do host iguais ao tarball oficial", "ok": not problemas, "problemas": problemas})
    finally:
        for b_, dirs, _a in os.walk(base):
            os.chmod(b_, 0o755)
        shutil.rmtree(base, ignore_errors=True)
    return out


def cache_npm_do_runner():
    """Cache do npm do usuário que chamou o sudo (onde o npm ci do host deixou os pacotes)."""
    import pwd
    u = os.environ.get("SUDO_USER")
    if u:
        return os.path.join(pwd.getpwnam(u).pw_dir, ".npm", "_cacache")
    # fora do sudo: onde o npm deste usuário guarda o cache (só um caminho; o conteúdo é conferido pelo sha512 do lockfile)
    try:
        c = subprocess.run(["npm", "config", "get", "cache"], capture_output=True, text=True, timeout=60).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        c = ""
    return os.path.join(c or os.path.expanduser("~/.npm"), "_cacache")


def pacotes_do_lock(lock):
    """{caminho em node_modules: entrada} do package-lock.json (v2/v3)."""
    return {k: v for k, v in lock.get("packages", {}).items() if k.startswith("node_modules/") and not v.get("link")}


def conferir_contra_lock(nm, lock):
    """Cada pacote instalado em nm confere com o lockfile (nome e versão), nenhum pacote a mais, nenhum obrigatório a menos."""
    esperado = pacotes_do_lock(lock)
    problemas, vistos = [], set()
    for base, dirs, arqs in os.walk(nm):
        rel = os.path.relpath(base, os.path.dirname(nm))
        if os.path.basename(base) in (".bin", ".cache") or "/.bin/" in rel + "/":
            dirs[:] = []
            continue
        if "package.json" in arqs and re.fullmatch(r"node_modules/(?:@[^/]+/)?[^/@.][^/]*(?:/node_modules/(?:@[^/]+/)?[^/@.][^/]*)*", rel):
            vistos.add(rel)
            if rel not in esperado:
                problemas.append(f"pacote fora do lockfile: {rel}")
                continue
            try:
                pj = json.loads(ler_texto(os.path.join(base, "package.json"), encoding="utf-8"))
            except (OSError, ValueError):
                problemas.append(f"package.json ilegível: {rel}")
                continue
            e = esperado[rel]
            nome = e.get("name") or rel.rsplit("node_modules/", 1)[1]
            if pj.get("version") != e.get("version") or pj.get("name") != nome:
                problemas.append(f"{rel}: {pj.get('name')}@{pj.get('version')} ≠ lockfile {nome}@{e.get('version')}")
    for rel, e in esperado.items():
        if rel not in vistos and not e.get("optional") and not e.get("devOptional"):
            problemas.append(f"pacote do lockfile não instalado: {rel}")
    return problemas


def instalar_dependencias(base, repo, node_dir):
    """node_modules reinstalado do lockfile da cópia, com o npm conferido, sem scripts, sem rede. (dir, registro, problemas)."""
    deps = os.path.join(base, "deps")
    os.mkdir(deps, 0o755)
    reg = {}
    try:
        for f in ("package.json", "package-lock.json"):
            shutil.copyfile(os.path.join(repo, f), os.path.join(deps, f))
        lock = json.loads(ler_texto(os.path.join(deps, "package-lock.json"), encoding="utf-8"))
        reg["lockfile_sha256"] = sha256_arquivo(os.path.join(deps, "package-lock.json"))
        sem_integridade = [k for k, v in pacotes_do_lock(lock).items() if not re.match(r"sha(512|384|256)-", v.get("integrity", ""))]
        if sem_integridade:
            return deps, reg, ["pacotes sem integridade (sha512) no lockfile: " + ", ".join(sem_integridade[:6])]
        cache = os.path.join(base, "npm-cache")
        origem = cache_npm_do_runner()
        if not os.path.isdir(origem):
            return deps, reg, [f"cache do npm não encontrado ({origem}): o npm ci do host não rodou"]
        shutil.copytree(origem, os.path.join(cache, "_cacache"), symlinks=False)
        npm = os.path.join(node_dir, "lib", "node_modules", "npm", "bin", "npm-cli.js")
        for f in ("npmrc-usuario", "npmrc-global"):
            open(os.path.join(base, f), "w").close()   # configurações vazias: nada do runner muda o npm
        env = {"PATH": os.path.join(node_dir, "bin") + ":/usr/bin:/bin", "HOME": base, "npm_config_userconfig": os.path.join(base, "npmrc-usuario"),
               "npm_config_globalconfig": os.path.join(base, "npmrc-global"), "npm_config_update_notifier": "false", "npm_config_fund": "false",
               "LANG": "C.UTF-8"}
        r = subprocess.run([os.path.join(node_dir, "bin", "node"), npm, "ci", "--ignore-scripts", "--offline", "--no-audit", "--no-fund",
                            "--cache", cache, "--loglevel=error"], cwd=deps, env=env, capture_output=True, text=True, timeout=900)
        shutil.rmtree(cache, ignore_errors=True)
        if r.returncode != 0:
            return deps, reg, ["npm ci (lockfile, sem scripts, offline) falhou: " + uma_linha((r.stderr or r.stdout)[-300:])]
        nm = os.path.join(deps, "node_modules")
        problemas = conferir_contra_lock(nm, lock)
        somente_leitura_arvore(deps)
        reg["dependencias"] = hash_dependencias(nm)
        reg["pacotes"] = len(pacotes_do_lock(lock))
        return deps, reg, problemas
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return deps, reg, [f"dependências não reinstaladas: {e}"]


def identidade_executor():
    """sha256 de cada arquivo do executor carregado (código-fonte, não bytecode)."""
    out = {}
    for m in list(sys.modules.values()):
        f = getattr(m, "__file__", None) or ""
        if f and os.path.dirname(os.path.abspath(f)) == AQUI and f.endswith(".py"):
            out[os.path.basename(f)] = sha256_arquivo(f)
    for f in ("sem_chaveiro.py", "area.py", "node-referencia.json", "proc.sh", os.path.basename(__file__)):
        out[f] = sha256_arquivo(os.path.join(AQUI, f))
    return dict(sorted(out.items()))


# ------------------------------------------------------------------------------------------
# Processos que etapas anteriores deixaram rodando (auditoria 8, N2)
# ------------------------------------------------------------------------------------------
def tabela_processos():
    """{pid: {"ppid", "inicio", "uid", "nome", "cgroup"}} de todos os processos visíveis."""
    out = {}
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            st = ler_bytes(f"/proc/{p}/stat").decode("utf-8", "replace")
            nome = st[st.index("(") + 1:st.rindex(")")]
            campos = st[st.rindex(")") + 2:].split()
            uid = int(next(l.split()[1] for l in ler_texto(f"/proc/{p}/status").splitlines() if l.startswith("Uid:")))
            cg = next((l.split(":", 2)[2].strip() for l in ler_texto(f"/proc/{p}/cgroup").splitlines() if l.startswith("0::")), "")
            out[int(p)] = {"ppid": int(campos[1]), "inicio": int(campos[19]), "uid": uid, "nome": nome, "cgroup": cg}
        except (OSError, ValueError, StopIteration, IndexError):
            continue
    return out


def ancestrais(tabela, pid):
    out = set()
    while pid in tabela and pid not in out:
        out.add(pid)
        pid = tabela[pid]["ppid"]
    return out


def residuais(tabela, eu):
    """Processos que o job deixou rodando: iniciados depois do Runner.Worker deste job, no cgroup dele (o do serviço do
    runner) ou com o UID dele, e que não são o executor nem um ancestral dele (o próprio runner continua). Não alcança
    quem saiu do cgroup e trocou de UID (root via sudo + systemd-run, por exemplo): limite documentado.
    Devolve (lista de PIDs, problema ou None)."""
    anc = ancestrais(tabela, eu)
    worker = next((p for p in sorted(anc, key=lambda p: tabela[p]["inicio"]) if tabela[p]["nome"].startswith("Runner.Worker")), None)
    if worker is None:
        return [], "Runner.Worker não encontrado entre os ancestrais do executor"
    w = tabela[worker]
    out = []
    for pid, t in tabela.items():
        if pid in anc or pid in (1, 2) or t["ppid"] == 2 or t["inicio"] < w["inicio"]:
            continue
        if (w["cgroup"] and t["cgroup"] == w["cgroup"]) or t["uid"] == w["uid"]:
            out.append(pid)
    return sorted(out), None


def em_runner(eu=None):
    """Há um Runner.Worker (GitHub Actions) entre os ancestrais deste processo?"""
    tab = tabela_processos()
    return any(tab[p]["nome"].startswith("Runner.Worker") for p in ancestrais(tab, eu or os.getpid()))


def encerrar_residuais(tabela_fn=tabela_processos, eu=None, prazo=3.0):
    """Encerra (SIGKILL) os processos residuais e confere que sumiram. Devolve (encerrados [(pid, nome, uid)], problemas)."""
    eu = eu or os.getpid()
    vistos, fim = {}, time.monotonic() + prazo
    while True:
        tab = tabela_fn()
        lista, problema = residuais(tab, eu)
        if problema:
            return [], [problema]
        if not lista:
            return sorted(vistos.values()), []
        if time.monotonic() > fim:
            return sorted(vistos.values()), [f"{len(lista)} processo(s) de etapas anteriores não terminaram: "
                                             + ", ".join(f"{p} {tab[p]['nome']}" for p in lista[:8])]
        for p in lista:
            vistos[p] = (p, tab[p]["nome"], tab[p]["uid"])
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.05)


def liberar(pasta):
    raiz = os.path.dirname(pasta) if os.path.basename(pasta) == "tests" else pasta
    for base, _dirs, _arqs in os.walk(raiz):
        os.chmod(base, 0o755)
    shutil.rmtree(raiz, ignore_errors=True)


def expandir(padroes, raiz):
    out = []
    for p in padroes:
        achados = sorted(glob.glob(os.path.join(raiz, p), recursive=True))
        out.extend(os.path.relpath(a, raiz) for a in achados if os.path.isfile(a))
    return out


def uma_linha(texto):
    """Nomes de arquivo vêm do patch: sem quebras de linha nem "::", não viram comandos do GitHub Actions no log."""
    return re.sub(r"[\x00-\x1f\x7f\x85\u2028\u2029]+", " ", str(texto)).replace("::", ": :")


def registrar(relatorio, item):
    relatorio["camadas"].append(item)
    relatorio["ok"] = relatorio["ok"] and item["ok"]
    estado = "OK" if item["ok"] else "REPROVADA"
    extra = f", esperado >= {item['esperado']}" if "esperado" in item else ""
    print(f"--- {item['camada']}: {estado} ({item.get('executados', 0)} executado(s){extra})")
    for p in item.get("problemas", []):
        print("    ✗", uma_linha(p))


def sem_saida(res):
    if not res.get("ok"):
        print(res.get("saida_final", "")[-1500:])
    return {k: v for k, v in res.items() if k != "saida_final"}


def como_usuario_original():
    """paridade.py cria worktrees no .git: roda como o usuário que chamou o sudo, não como root."""
    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if os.geteuid() != 0 or not uid:
        return None

    def baixar():
        os.setgroups([])        # A12-01: sem os grupos suplementares do root (antes ficavam: grupo 0 no filho)
        os.setgid(int(gid))
        os.setuid(int(uid))
    return baixar


# Causa principal de uma execução isolada que não terminou de forma confiável (auditoria 6, B1). A ordem importa: a
# primeira que aparece é a causa; as outras costumam ser consequência (tempo esgotado → processos restantes, canal
# incompleto) e variam de uma execução para outra.
INCONCLUSIVO = (("montagem", "área isolada não montou"), ("tempo_esgotado", "tempo esgotado"),
                ("comunicacao_encerrada", "encerrou a comunicação"), ("sessao_comprometida", "sessão comprometida"),
                ("canal_incompleto", "canal confiável incompleto"), ("arquivos_alterados_durante", "mudaram durante a execução"),
                ("processos_restantes", "continuavam vivos"), ("processos_restantes", "ainda vivos no host"))
INFRA = tuple(m for _c, m in INCONCLUSIVO)


def causa_inconclusiva(problemas):
    """Código estável da causa principal, ou None se nada indica falha de infraestrutura."""
    for codigo, marca in INCONCLUSIVO:
        if any(marca in p for p in problemas):
            return codigo
    return None


def fora_do_conteudo(rel):
    """Fora da varredura do disco: dependências instaladas, o próprio git e a saída do build (pastas do topo)."""
    return rel.split("/", 1)[0] in ("node_modules", ".git", ".next")


def conteudo_em_disco(raiz=None):
    """[(caminho, modo, blob)] de cada entrada que existe no disco (auditoria 7, B1-R1; auditoria 8, N3): modo 100755/100644
    pelo bit de execução, 120000 para link (o conteúdo do link é o destino), como o git registra. Tipos que o git não
    registra ficam explícitos e nunca batem com o commit: "hardlink" (arquivo com mais de um nome), "especial" (FIFO,
    socket, dispositivo). Pastas vazias não contam. Nada é ignorado aqui (os gerados são tratados na comparação)."""
    raiz = raiz or ROOT
    out = []
    for base, dirs, arqs in os.walk(raiz):
        for x in list(dirs):
            pa = os.path.join(base, x)
            rel = os.path.relpath(pa, raiz)
            if base == raiz and fora_do_conteudo(rel):
                dirs.remove(x)
            elif os.path.islink(pa):
                out.append((rel, "120000", blob_git(os.readlink(pa).encode())))
                dirs.remove(x)
        for a in arqs:
            pa = os.path.join(base, a)
            rel = os.path.relpath(pa, raiz)
            if base == raiz and fora_do_conteudo(rel):
                continue   # .git pode ser um arquivo (worktree)
            st = os.lstat(pa)
            if stat.S_ISLNK(st.st_mode):
                out.append((rel, "120000", blob_git(os.readlink(pa).encode())))
            elif stat.S_ISREG(st.st_mode):
                modo = "100755" if st.st_mode & 0o111 else "100644"
                out.append((rel, "hardlink" if st.st_nlink > 1 else modo, blob_git(ler_bytes(pa))))
            else:
                out.append((rel, "especial", stat.filemode(st.st_mode)))
    return sorted(out)


def conteudo_do_commit(ref="HEAD", raiz=None):
    """O mesmo formato, a partir do commit (git ls-tree), com TUDO que o commit rastreia. None se não puder ser lido."""
    itens = arvore_git(ref, None, raiz)   # A16-04: o mesmo leitor de manifesto()
    if itens is None:
        return None
    return sorted((rel, "160000" if tipo == "commit" else modo, blob) for rel, modo, tipo, blob in itens)


def resumo_conteudo(lista):
    """SHA-256 da lista canônica de (caminho, modo, blob), ordenada antes (a ordem de leitura não importa)."""
    return hashlib.sha256(json.dumps(sorted(map(list, lista)), ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def diferencas_conteudo(disco, commit):
    """Caminhos em que o disco difere do commit. Um arquivo gerado (GERADOS) só é ignorado se o commit não o rastreia: se
    rastreia, precisa ser idêntico. Um caminho do commit que a varredura não alcança (node_modules/, .git/, .next/ no
    topo) é diferença: não dá para conferir, então não passa."""
    a, b = {c: (m, h) for c, m, h in disco}, {c: (m, h) for c, m, h in (commit or [])}
    return sorted(c for c in set(a) | set(b) if a.get(c) != b.get(c) and not (c not in b and GERADOS.fullmatch(c)))


def commit_testado(raiz=None):
    r = subprocess.run(["git", "-c", "safe.directory=*", "rev-parse", "HEAD"], cwd=raiz or ROOT, capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def chave_canonica_item(item):
    """A15-02 (16ª etapa): a ordem dos itens na evidência canônica (contrato com o liberador, que confere a mesma ordem):
    o JSON do item com chaves ordenadas. Itens globais (arquivo vazio) vêm antes dos por arquivo."""
    return json.dumps(item, sort_keys=True, ensure_ascii=False)


def evidencia_canonica(arvore, referencia, itens, commit="", conteudo="", extra=None):
    """Estrutura canônica da evidência da 5b (B1): só dados estáveis e materiais, com chaves e itens ordenados.
    Fica de fora tudo que muda só porque o job rodou de novo: PIDs, horários, durações, pastas temporárias, textos de erro.
    Versão 2 (auditoria 7): também o commit testado e o hash do conteúdo efetivamente testado.
    Versão 3 (auditoria 8): o conteúdo é o da cópia imutável que a área executou (tudo que o commit rastreia, conferido
    objeto a objeto), não o disco do runner.
    Versão 4 (auditoria 9): também a identidade esperada (tipo, SHA esperado, base, pais, árvore recalculada), o lockfile,
    as dependências instaladas, o node (versão, sha256, conferido ou não), o python e o sha256 do executor (extra)."""
    ev = {"versao": 4, "etapa": "5b", "commit": commit or "", "arvore": arvore or "", "referencia": referencia or "",
          "conteudo": conteudo or "", "itens": sorted(itens, key=chave_canonica_item)}
    for k, v in (extra or {}).items():
        if k not in ev:
            ev[k] = v
    return ev


def resumo_integridade(evidencia):
    """Identifica a evidência que um dono libera (o comentário de liberação cita este valor): hash da estrutura canônica."""
    texto = json.dumps(evidencia, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()   # A12-12: sha256 inteiro (antes 64 bits)


def arvore_testada(raiz=None):
    """Árvore git do commit testado (na CI de PR: o commit de merge). Muda se o conteúdo testado mudar."""
    r = subprocess.run(["git", "-c", "safe.directory=*", "rev-parse", "HEAD^{tree}"], cwd=raiz or ROOT, capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def camada_isolada(sha, arquivos, esperado, confiaveis, origem, conjunto_ok, node_modules=None, timeout=TIMEOUT, copia=None):
    """5b. Um arquivo do patch não pode esconder a regressão de outro (auditoria 4).

    Auditoria 5: nenhum resultado desta etapa vira aprovação sozinho. Com problema, ela NUNCA tem ok=True:
      - agente: reprovada (o patch é recusado);
      - pessoa: bloqueada ("bloqueio": "integridade"): o check fica vermelho até o dono liberar explicitamente esta
        evidência neste commit (.github/ops/liberar_integridade.py). Sem liberação, continua reprovado.
    Classes: "falha" (sozinho sobre a main, o arquivo não passa: regressão mascarada ou dependência entre arquivos, que
    não dá para distinguir) e "inconclusivo" (a execução isolada não chegou a um resultado: infraestrutura, tempo,
    processo interrompido, limite de arquivos, comparação impossível). As duas bloqueiam do mesmo jeito."""
    item = {"camada": "5b. camada A isolada — um arquivo do patch por vez", "ok": True, "problemas": []}
    # auditoria 8 (N2): o conteúdo testado é o da cópia imutável (o commit reconstruído dos objetos conferidos), não o disco
    lista = copia["lista"] if copia else None
    conteudo_inicio = resumo_conteudo(lista if lista is not None else conteudo_do_commit() or [])
    alterados = arquivos_alterados(sha, lista=lista)
    inconclusivos, falhas, itens = [], [], []
    if alterados is None:
        inconclusivos.append("não foi possível comparar o patch com o commit confiável")
        itens.append({"classe": "inconclusivo", "codigo": "comparacao_impossivel", "arquivo": ""})
        alterados = []
    item["alterados"] = alterados
    todos = len(alterados)
    alterados = [a for a in alterados if CARREGAVEL.search(a)]
    print(f"\n=== 5b. camada A isolada: {todos} arquivo(s) alterado(s), {len(alterados)} de código")
    if not inconclusivos and (todos < 2 or not alterados):
        return {**item, "executados": 0, "nota": "no máximo um arquivo alterado (ou nenhum de código): a execução 5 já é isolada"}
    if len(alterados) > MAX_ISOLADOS:
        inconclusivos.append(f"{len(alterados)} arquivos alterados (máximo {MAX_ISOLADOS}): execução isolada não realizada")
        itens.append({"classe": "inconclusivo", "codigo": "limite_arquivos", "arquivo": "", "quantidade": len(alterados), "arquivos": sorted(alterados)})
    elif conjunto_ok and not inconclusivos:
        res = execucao_isolada(sha, alterados, arquivos, esperado, confiaveis, node_modules, timeout=timeout, copia=copia)
        item["executados"] = sum(r.get("executados", 0) for r in res.values())
        for a, r in res.items():
            print(f"    {uma_linha(a)}: {'OK' if r['ok'] else 'falhou'} ({r.get('executados', 0)} executado(s))")
            if r["ok"]:
                continue
            detalhe = "; ".join(r["problemas"])[:160]   # só para o log: pode ter PIDs e tempos
            causa = causa_inconclusiva(r["problemas"])
            if causa and not r.get("contagem", {}).get("fail"):
                inconclusivos.append(f"{a}: a execução isolada não terminou de forma confiável: {detalhe}")
                itens.append({"classe": "inconclusivo", "codigo": causa, "arquivo": a})
            else:
                falhas.append(f"{a}: sozinho sobre a main, não passa nos testes confiáveis; com os outros arquivos do patch, passa "
                              f"(depende deles ou está sendo mascarado por eles): {detalhe}")
                c = r.get("contagem", {})
                itens.append({"classe": "falha", "codigo": "falha_isolada", "arquivo": a, "testes_falhos": r.get("falhos", []),
                              "contagem": {k: int(c.get(k) or 0) for k in ("tests", "pass", "fail", "cancelled")}})   # A13-08: sempre inteiros
    elif not conjunto_ok:
        # a execução 5 já reprovou: a 5b não roda e não precisa decidir nada (o resultado final já é reprovado)
        return {**item, "executados": 0, "nota": "a execução conjunta (5) reprovou: execução isolada não necessária"}
    if copia and conferir_copia_imutavel(copia):
        inconclusivos.append("a cópia imutável mudou durante a execução isolada")
        itens.append({"classe": "inconclusivo", "codigo": "arquivos_alterados_durante", "arquivo": ""})
    problemas = falhas + inconclusivos
    item["falhas"], item["inconclusivos"] = falhas, inconclusivos
    item["evidencia"] = evidencia_canonica((copia or {}).get("arvore") or arvore_testada(), sha, itens, commit=(copia or {}).get("commit") or commit_testado(),
                                           conteudo=conteudo_inicio, extra=(copia or {}).get("identidade_evidencia"))
    if not problemas:
        return item
    item["ok"] = False
    if origem == "pessoa":
        resumo = resumo_integridade(item["evidencia"])
        for p in problemas:
            print(f"::error::{uma_linha('integridade da 5b (bloqueado até liberação explícita do dono): ' + p)}")
        return {**item, "bloqueio": "integridade", "resumo": resumo,
                "problemas": ["BLOQUEADO (exige liberação explícita do dono neste commit): " + p for p in problemas]}
    return {**item, "problemas": problemas}


def estado_final(relatorio):
    """(estado, código de saída). Só "aprovado" sai com 0. "bloqueado" (3) só quando TODAS as etapas com problema são
    bloqueios de integridade da 5b de um PR de pessoa: qualquer outra falha, ou uma etapa incoerente (ok com
    problemas na 5b), é "reprovado" (1). Um aviso nunca é aprovação."""
    # etapas informativas (guardiões da main num PR de pessoa que muda a área de confiança) não decidem: os da branch decidem
    ruins = [c for c in relatorio.get("camadas", []) if not c.get("ok") and not (c.get("informativo") and not c.get("camada", "").startswith("5b."))]
    incoerente = [c for c in relatorio.get("camadas", []) if c.get("camada", "").startswith("5b.") and c.get("ok") and c.get("problemas")]
    if not ruins and not incoerente and relatorio.get("ok") and relatorio.get("camadas"):
        return "aprovado", 0
    if ruins and not incoerente and relatorio.get("origem") == "pessoa" and all(c.get("bloqueio") == "integridade" for c in ruins):
        return "bloqueado", 3
    return "reprovado", 1


def modo_isolado(sha=None, diretorio=None, autoteste=True, origem="agente", remoto=None, esperado=None, node_sem_verificacao=False):
    """origem: "agente" (branch da Central: qualquer diferença na área de confiança reprova) ou
    "pessoa" (PR de pessoa: a diferença é registrada e exige revisão do dono; os guardiões da main
    rodam como informação e os da branch são obrigatórios). Os testes existentes (camada A) vêm
    SEMPRE do commit confiável, nos dois casos."""
    relatorio = {"modo": "isolado", "camadas": [], "ok": True, "origem": origem, "confiavel": sha or f"pasta {diretorio} (não vale como prova)"}
    problema = isolamento_disponivel()
    if problema:
        registrar(relatorio, {"camada": "0. pré-condição", "ok": False, "problemas": [problema]})
        return relatorio
    # 0a. (A12-05) interpretador e ferramentas usadas como root: só de caminhos do root que ninguém mais grava
    problemas = ferramentas_do_host()
    registrar(relatorio, {"camada": "0a. ferramentas do host (root, PATH confiável)", "ok": not problemas, "problemas": problemas,
                          "path": os.environ.get("PATH", "")})
    if problemas:
        return relatorio

    # 0b. processos que etapas anteriores do job deixaram rodando (auditoria 8, N2): encerrados e conferidos ANTES de tudo.
    #     Na CI: reconhecida pelo Runner.Worker entre os ancestrais (o sudo do runner descarta o ambiente, inclusive
    #     GITHUB_ACTIONS); se a variável disser CI e não houver Runner.Worker, reprova. Fora da CI não há job a delimitar.
    if em_runner() or os.environ.get("GITHUB_ACTIONS") == "true":
        encerrados, problemas = encerrar_residuais()
        registrar(relatorio, {"camada": "0b. processos residuais de etapas anteriores", "ok": not problemas, "problemas": problemas,
                              "encerrados": [{"pid": p, "nome": n, "uid": u} for p, n, u in encerrados]})
        for p, n, u in encerrados:
            print(f"    encerrado: {p} {uma_linha(n)} (uid {u})")
        if problemas:
            return relatorio
    # A12-10: pastas privadas de executores que morreram sem limpar (SIGKILL não roda trap): só as de dono morto
    removidas, mantidas = limpar_privadas_orfas()
    for d in removidas:
        print(f"    pasta privada órfã removida: {d}")
    for d, motivo in mantidas:
        print(f"    pasta privada mantida: {d} ({motivo})")
    # namespace de montagem privado e tmpfs do root: as cópias que a área executa ficam onde o host não alcança
    try:
        area_privada()
    except (OSError, area.Falha) as e:
        registrar(relatorio, {"camada": "0. pré-condição", "ok": False, "problemas": [f"área privada do executor não montou: {e}"]})
        return relatorio

    # 0. origem confiável: o commit existe e (na CI) ainda é a main remota
    if sha:
        problemas = [] if commit_existe(sha) else [f"commit confiável {sha[:12]} não encontrado no repositório local"]
        if not problemas and remoto:
            p = conferir_main(remoto, sha)
            if p:
                problemas.append(p)
        registrar(relatorio, {"camada": "0. origem confiável (commit da main)", "ok": not problemas, "problemas": problemas, "sha": sha})
        if problemas:
            return relatorio

    # 0c. identidade do objeto testado (auditoria 9, A9-01/A9-04): HEAD é exatamente o PR, o commit ou o patch esperado
    if sha:
        ident, problemas = conferir_identidade(esperado, sha)
        relatorio["identidade"] = ident
        registrar(relatorio, {"camada": "0. identidade do objeto testado", "ok": not problemas, "problemas": problemas, "identidade": ident})
        if problemas:
            return relatorio

    # 1a. nenhum link simbólico (agente ou pessoa). O PID 1 confere de novo em cada execução.
    links = links_no_repositorio()
    registrar(relatorio, {"camada": "1. links simbólicos no repositório", "ok": not links,
                          "problemas": ["link simbólico ou submódulo no repositório (não permitido): " + ", ".join(links[:8])] if links else []})
    if links:
        return relatorio

    # 1c. o que está em disco é exatamente o commit testado (auditoria 7, B1-R1): arquivo modificado, novo, apagado ou
    #     com outro modo reprova. Assim a evidência (commit, árvore, conteúdo) descreve o que de fato roda.
    conteudo_inicial = None
    if sha:
        disco, doc = conteudo_em_disco(), conteudo_do_commit()
        dif = diferencas_conteudo(disco, doc) if doc is not None else ["(commit testado ilegível)"]
        registrar(relatorio, {"camada": "1. conteúdo em disco igual ao commit testado", "ok": not dif,
                              "problemas": ["arquivos em disco diferentes do commit testado (modificados, novos, apagados ou com outro modo): "
                                            + ", ".join(dif[:8])] if dif else []})
        if dif:
            return relatorio
        conteudo_inicial = resumo_conteudo(disco)

    # 1d. cópia imutável do commit testado (auditoria 8, N2): é ela que a área executa, não o checkout
    copia = None
    if sha:
        commit = relatorio["identidade"].get("commit") or ""
        copia = criar_copia(commit, reinstalar=True, node_sem_verificacao=node_sem_verificacao) if re.fullmatch(r"[0-9a-f]{40}", commit) \
            else {"problemas": ["commit testado ilegível"]}
        if not copia["problemas"] and doc is not None and copia["lista"] != doc:
            copia["problemas"].append("a cópia reconstruída dos objetos difere do índice do commit (git ls-tree): "
                                      + ", ".join(diferencas_conteudo(copia["lista"], doc)[:8]))
        relatorio["copia"] = {k: copia.get(k) for k in ("commit", "arvore", "dependencias", "node_hash", "node_info", "dep_info")}
        relatorio["executor"] = identidade_executor()
        relatorio["python"] = sys.version.split()[0]
        ident = relatorio["identidade"]
        copia["identidade_evidencia"] = {
            "identidade": {k: ident.get(k, "") for k in ("tipo", "esperado", "base", "pais", "arvore_esperada", "patch_sha256")},
            "lockfile": (copia.get("dep_info") or {}).get("lockfile_sha256", ""), "dependencias": copia.get("dependencias") or "",
            "node": {k: (copia.get("node_info") or {}).get(k, "") for k in ("versao", "sha256_tarball", "sha256_node", "verificado")},
            "python": relatorio["python"], "executor": hashlib.sha256(json.dumps(relatorio["executor"], sort_keys=True).encode()).hexdigest()}
        if copia.get("lista") is not None:
            relatorio["copia"]["conteudo"] = resumo_conteudo(copia["lista"])
        registrar(relatorio, {"camada": "1. cópia imutável do commit testado (objetos do git conferidos)", "ok": not copia["problemas"],
                              "problemas": copia["problemas"], "executados": len(copia.get("lista") or [])})
        ni, di = copia.get("node_info") or {}, copia.get("dep_info") or {}
        if ni:
            print(f"    node {ni.get('versao')} ({ni.get('arquivo', '')}): tarball sha256 {ni.get('sha256_tarball', '-')}, binário {ni.get('sha256_node', '-')}; "
                  f"{'conferido: ' + ni.get('fonte', '') if ni.get('verificado') else 'NÃO verificado: ' + ni.get('motivo', '')}")
        if di:
            print(f"    dependências: {di.get('pacotes', '?')} pacotes do lockfile {di.get('lockfile_sha256', '-')[:16]}, instaladas {str(di.get('dependencias', '-'))[:16]}")
        if copia["problemas"]:
            return relatorio
    repo_x = copia["repo"] if copia else ROOT
    nm_x = copia["node_modules"] if copia else None
    node_x = copia["node"] if copia else None

    # 1b. área de confiança igual ao commit confiável (lista e conteúdo, inclusive não rastreados)
    proprios_guardioes = False
    if sha:
        diferencas = diferencas_area_confianca(sha)
        if diferencas and origem == "pessoa":
            proprios_guardioes = True
            registrar(relatorio, {"camada": "1. integridade da área de confiança", "ok": True, "aviso": True,
                                  "problemas": ["PR de pessoa muda a área de confiança (exige revisão do dono): " + ", ".join(diferencas[:8])]})
        else:
            registrar(relatorio, {"camada": "1. integridade da área de confiança", "ok": not diferencas,
                                  "problemas": [".github ou tests/seguranca diferem da main: " + ", ".join(diferencas[:8])] if diferencas else []})
            if diferencas:
                return relatorio

    # 2. testes confiáveis, somente leitura, conferidos contra o manifesto do git e com hash registrado
    confiaveis, esperado_git, problemas = extrair_confiaveis(sha, diretorio)
    registrar(relatorio, {"camada": "2. testes confiáveis extraídos do commit", "ok": not problemas, "problemas": problemas,
                          "executados": len(esperado_git or {})})
    if problemas:
        liberar(confiaveis)
        return relatorio
    entrada = tempfile.mkdtemp(prefix="entrada-", dir=base_temp())
    os.chmod(entrada, 0o755)
    try:
        hashes_confiaveis = hash_arvore([confiaveis])
        print(f"\n=== 2. testes confiáveis extraídos ({len(hashes_confiaveis)} arquivos, somente leitura)")

        # 3. autoteste do executor: ataques reais, cada um na área isolada
        if autoteste:
            print("\n=== 3. autoteste do executor (executor_test.py)")
            # A12-05: o node que o autoteste usa é o da cópia conferida (do root, somente leitura), nunca o do runner
            if node_x and os.geteuid() == 0:
                os.environ["PATH"] = path_confiavel([os.path.join(node_x, "bin")] + os.environ.get("PATH", "").split(":"))
                achado = os.path.realpath(shutil.which("node") or "")
                if achado != os.path.realpath(os.path.join(node_x, "bin", "node")):
                    registrar(relatorio, {"camada": "3. autoteste do executor", "ok": False, "problemas": [
                        f"o node conferido não entrou no PATH confiável ({caminho_confiavel(os.path.join(node_x, 'bin', 'node'))}); node achado: {achado or 'nenhum'}"]})
                    return relatorio
            dono_obj = (int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"])) if os.geteuid() == 0 and os.environ.get("SUDO_UID") else None
            bytecode_antes = bytecode_no_checkout() if dono_obj else set()
            objetos, antes_obj, erro_obj = None, {}, None
            if dono_obj:
                try:
                    objetos = pasta_de_objetos()
                    antes_obj = objetos_do_root(objetos)
                except (OSError, ValueError) as e:
                    erro_obj = f"levantamento antes do autoteste: {e}"
            registrar(relatorio, {"camada": "3. autoteste do executor", **rodar_resumo_host([*PY_FILHO, "tests/seguranca/executor_test.py"])})
            if dono_obj:
                # 27ª etapa (A27-01 na 28ª): os objetos do git que o autoteste (root) gravou voltam ao usuário do runner antes
                # da camada 4, sem janela entre conferir e alterar (descritores, identidade e conteúdo conferidos)
                n_obj, prob_obj = (0, [erro_obj]) if erro_obj else devolver_objetos_ao_usuario(objetos, antes_obj, dono_obj)
                registrar(relatorio, {"camada": "3b. objetos do git gravados pelo autoteste devolvidos ao usuário do runner", "ok": not prob_obj,
                                      "problemas": prob_obj, "executados": n_obj})
                # 29ª etapa (A28-05): o autoteste roda como root e não pode deixar bytecode no checkout (todo Python dele usa -B)
                novos_pyc = sorted(bytecode_no_checkout() - bytecode_antes)
                registrar(relatorio, {"camada": "3c. nenhum bytecode criado pelo autoteste (root) no checkout", "ok": not novos_pyc,
                                      "problemas": [f"bytecode criado pelo autoteste: {x}" for x in novos_pyc[:10]], "executados": 0})

        # 4. A: guardiões TypeScript pelo canal (o código de src/ roda em outro processo). A saída do
        #    motor Python (paridade) é calculada no host e entra somente leitura.
        print("\n=== 4. camada A: guardiões TypeScript")
        # A10-03: com o patch da Central, o inventário e os cenários descrevem o commit-base (a main), não main + patch
        snap = {}
        if (relatorio.get("identidade") or {}).get("tipo") == "patch":
            dono = (int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"])) if os.geteuid() == 0 and os.environ.get("SUDO_UID") else None
            snap = snapshot_base(sha, ROOT, dono)
        if snap.get("problemas"):
            par = subprocess.CompletedProcess([], 1, "", "; ".join(snap["problemas"]))
        else:
            par = subprocess.run([*PY_FILHO, "tests/seguranca/paridade.py"], cwd=snap.get("repo") or ROOT, capture_output=True, text=True,
                                 preexec_fn=como_usuario_original(), env=ambiente_python_filho())
        sobra = remover_snapshot(snap)
        if sobra:
            registrar(relatorio, {"camada": "4. limpeza do estado-base", "ok": False, "problemas": sobra})
        if par.returncode != 0:
            registrar(relatorio, {"camada": "4. camada A — guardiões TS", "ok": False, "problemas": ["paridade.py falhou: " + par.stderr[-300:]]})
        else:
            with open(os.path.join(entrada, "paridade.json"), "w") as f_:
                f_.write(par.stdout)
            os.chmod(os.path.join(entrada, "paridade.json"), 0o444)
            g = "tests/seguranca/guardioes.test.ts"
            esperado = declaracoes(ler_texto(os.path.join(confiaveis, "seguranca", "guardioes.test.ts"), encoding="utf-8"))
            res = rodar_node_test([g], esperado, testes=confiaveis, entrada=entrada, paridade=True, rpc=True, repo=repo_x, node_modules=nm_x, node_prefix=node_x)
            item = {"camada": "4. camada A — guardiões TS (versão da main)", **sem_saida(res)}
            if proprios_guardioes:
                # PR de pessoa que muda a segurança: os guardiões da main podem afirmar o que o PR muda
                item["informativo"] = True
                item["camada"] += " — informativo"
                print(f"--- {item['camada']}: {'OK' if item['ok'] else 'falhou'} ({item.get('executados', 0)} executado(s))")
                relatorio["camadas"].append(item)
                esperado = declaracoes(ler_texto(os.path.join(repo_x, g), encoding="utf-8"))
                res = rodar_node_test([g], esperado, entrada=entrada, paridade=True, rpc=True, repo=repo_x, node_modules=nm_x, node_prefix=node_x)
                registrar(relatorio, {"camada": "4. camada A — guardiões TS (versão da branch, revisada pelo dono)", **sem_saida(res)})
            else:
                registrar(relatorio, item)

        # 5. A: testes existentes, na versão do commit confiável, contra o código do patch, pelo canal
        print("\n=== 5. camada A: testes existentes (versão confiável) contra o código do patch")
        unit = sorted(c[len("tests/"):] for c in (esperado_git or {}) if re.fullmatch(r"tests/(unit|correcoes/.+)\.test\.ts", c)) if sha \
            else expandir(["unit.test.ts", "correcoes/**/*.test.ts"], confiaveis)
        arquivos = ["tests/" + a for a in unit]
        esperado = sum(declaracoes(ler_texto(os.path.join(confiaveis, a), encoding="utf-8")) for a in unit)
        if not arquivos:
            registrar(relatorio, {"camada": "5. camada A — testes confiáveis", "ok": False, "problemas": ["nenhum teste confiável encontrado no commit de referência"]})
        else:
            res = rodar_node_test(arquivos, esperado, testes=confiaveis, rpc=True, repo=repo_x, node_modules=nm_x, node_prefix=node_x)
            registrar(relatorio, {"camada": "5. camada A — testes confiáveis", "arquivos": arquivos, **sem_saida(res)})
            if sha:
                registrar(relatorio, camada_isolada(sha, arquivos, esperado, confiaveis, origem, res["ok"], copia=copia))

        # 6. banco e migrations (testes confiáveis; migrations do patch)
        print("\n=== 6. banco e migrations")
        for nome, cmd in (("db", ["node", "tests/db.test.mjs"]), ("migrations", ["node", "tests/migrations.test.mjs"])):
            res = rodar_resumo_isolado(cmd, testes=confiaveis, repo=repo_x, node_modules=nm_x, node_prefix=node_x)
            registrar(relatorio, {"camada": f"6. banco — {nome}", **sem_saida(res)})

        # 7. B: testes novos ou alterados pelo patch (alegações do próprio patch), depois de tudo que é confiável
        print("\n=== 7. camada B: testes novos do patch")
        novos = []
        for a in expandir(["tests/**/*.test.ts", "tests/**/*.test.mjs"], repo_x):
            rel = a[len("tests/"):]
            if rel.startswith("seguranca/"):
                continue
            conf = os.path.join(confiaveis, rel)
            if not os.path.exists(conf) or ler_bytes(conf) != ler_bytes(os.path.join(repo_x, a)):
                novos.append(a)
        item = {"camada": "7. camada B — testes do patch", "arquivos": novos}
        if not novos:
            item.update({"ok": True, "problemas": [], "executados": 0, "esperado": 0})
        else:
            problemas, esperado = [], 0
            for a in novos:
                t = ler_texto(os.path.join(repo_x, a), encoding="utf-8")
                n = declaracoes(t)
                esperado += n
                if n == 0:
                    problemas.append(f"{a}: arquivo de teste sem nenhum test() legível")
                for motivo in proibidos(t):
                    problemas.append(f"{a}: {motivo}")
            res = rodar_node_test(novos, esperado, repo=repo_x, node_modules=nm_x, node_prefix=node_x)
            res["problemas"] = problemas + res["problemas"]
            res["ok"] = res["ok"] and not problemas
            item.update(sem_saida(res))
        registrar(relatorio, item)

        # 8. testes confiáveis intactos e origem ainda válida depois de tudo
        problemas = [] if hash_arvore([confiaveis]) == hashes_confiaveis else ["os testes confiáveis mudaram durante a execução"]
        if conteudo_inicial is not None:
            # o disco continua igual ao commit (gerados não rastreados nos lugares em que são gerados não contam: o
            # typecheck e o python do host os criam; a área nunca os executa, ela roda a cópia imutável)
            dif = diferencas_conteudo(conteudo_em_disco(), conteudo_do_commit() or [])
            if dif:
                problemas.append("o conteúdo em disco mudou durante a validação: " + ", ".join(dif[:8]))
        if esperado_git is not None:
            problemas += conferir_copia(confiaveis, esperado_git)
        if copia:
            problemas += conferir_copia_imutavel(copia)
        if sha and remoto:
            p = conferir_main(remoto, sha)
            if p:
                problemas.append(p)
        registrar(relatorio, {"camada": "8. hashes dos testes confiáveis e origem no fim", "ok": not problemas, "problemas": problemas})
    finally:
        liberar(confiaveis)
        liberar(entrada)
    return relatorio


def conferir_base_dos_guardioes(base):
    """A10-03: o commit-base dos guardiões precisa ser HEAD (nada aplicado) ou o ÚNICO pai de HEAD (o commit temporário
    do patch da Central). Qualquer outra relação → problemas (falha fechada)."""
    if not re.fullmatch(r"[0-9a-f]{40}", base or ""):
        return ["--base-commit precisa ser um SHA completo"]
    try:
        head = git("rev-parse", "HEAD").stdout.strip()
        if head == base:
            return []
        _arv, pais = ler_commit(head, ROOT)
    except (OSError, ValueError) as e:
        return [f"commit em HEAD ilegível: {e}"]
    if pais != [base]:
        return [f"o commit-base {base[:12]} não é o único pai de HEAD {head[:12]} (pais: {[p[:12] for p in pais]})"]
    return []


def modo_guardioes(suites, base=None):
    relatorio = {"modo": "guardioes", "camadas": [], "ok": True}
    cwd, snap = None, {}
    for nome in suites:
        if nome not in SUITES_HOST:
            raise SystemExit(f"suíte desconhecida: {nome}")
    if base:
        problemas = conferir_base_dos_guardioes(base)
        if not problemas:
            snap = snapshot_base(base)
            problemas = snap["problemas"]
        relatorio["base"] = {"commit": base, "arvore": snap.get("arvore", "")}
        registrar(relatorio, {"camada": "0. estado-base dos guardiões (commit-base reconstruído dos objetos conferidos)", "ok": not problemas,
                              "problemas": problemas})
        if problemas:
            remover_snapshot(snap)
            return relatorio
        cwd = snap["repo"]
    try:
        for nome in suites:
            print(f"\n=== guardiões (host): {nome}" + (f" — estado-base {base[:12]}" if base else ""))
            registrar(relatorio, {"camada": nome, **rodar_resumo_host(SUITES_HOST[nome], cwd=cwd)})
    finally:
        sobra = remover_snapshot(snap)
        if sobra:
            registrar(relatorio, {"camada": "limpeza do estado-base", "ok": False, "problemas": sobra})
    return relatorio


def main():
    fixar_path_confiavel()
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    modo, saida, resto = sys.argv[1], sys.argv[2], sys.argv[3:]
    if modo == "guardioes":
        base = None
        if "--base-commit" in resto:
            i = resto.index("--base-commit")
            if i + 1 >= len(resto):
                raise SystemExit("--base-commit precisa de um SHA")
            base = resto[i + 1]
            resto = resto[:i] + resto[i + 2:]
            if not re.fullmatch(r"[0-9a-f]{40}", base):
                raise SystemExit("--base-commit precisa ser um SHA completo")
        rel = modo_guardioes(resto, base)
    elif modo == "isolado":
        def valor(op):
            return resto[resto.index(op) + 1] if op in resto and resto.index(op) + 1 < len(resto) else None
        sha, diretorio = valor("--confiavel-sha"), valor("--confiavel-dir")
        origem, remoto = valor("--origem") or "agente", valor("--conferir-main")
        if sha:
            if not re.fullmatch(r"[0-9a-f]{40}", sha):
                raise SystemExit("--confiavel-sha precisa ser um SHA completo")
        elif diretorio:
            if os.environ.get("GITHUB_ACTIONS") == "true" or em_runner():
                raise SystemExit("--confiavel-dir não vale na CI: a referência confiável é um commit da main (--confiavel-sha)")
        else:
            raise SystemExit("informe --confiavel-sha (ou --confiavel-dir, só fora da CI)")
        if origem not in ("agente", "pessoa"):
            raise SystemExit("--origem deve ser agente ou pessoa")
        esperado = None
        if valor("--esperado-pr"):
            esperado = {"tipo": "pr", "head": valor("--esperado-pr")}
        elif valor("--esperado-commit"):
            esperado = {"tipo": "commit", "sha": valor("--esperado-commit")}
        elif valor("--esperado-patch"):
            esperado = {"tipo": "patch", "arquivo": valor("--esperado-patch"), "sha256": valor("--esperado-patch-sha256") or ""}
        for k in ("head", "sha"):
            if esperado and k in esperado and not re.fullmatch(r"[0-9a-f]{40}", esperado[k] or ""):
                raise SystemExit("o SHA esperado precisa ser completo")
        if esperado and esperado["tipo"] == "patch" and not re.fullmatch(r"[0-9a-f]{64}", esperado["sha256"]):
            raise SystemExit("--esperado-patch-sha256 precisa ser um sha256 completo")
        sem_ver = "--node-sem-verificacao" in resto
        if sem_ver and (os.environ.get("GITHUB_ACTIONS") == "true" or em_runner()):
            raise SystemExit("--node-sem-verificacao não vale na CI")
        # interrupção (SIGTERM/SIGHUP/SIGINT) vira SystemExit: a limpeza do finally roda e o resultado é reprovado
        instalar_sinais()   # A10-05: o sinal fica anotado (ver ao_sinal)
        try:
            rel = modo_isolado(sha, diretorio, autoteste="--sem-autoteste" not in resto, origem=origem, remoto=remoto, esperado=esperado,
                               node_sem_verificacao=sem_ver)
        finally:
            limpeza = encerrar_todas_as_caixas("fim do executor") + list(dict.fromkeys(FALHAS_ENCERRAMENTO)) + encerrar_area_privada()
            limpeza = list(dict.fromkeys(limpeza))
            for p_ in limpeza:
                print(f"::warning::limpeza: {p_}")
        rel["limpeza"] = limpeza or "ok"
        if limpeza:
            # A10-05: limpeza não confirmada é falha explícita, nunca aprovação
            registrar(rel, {"camada": "limpeza da área isolada (conferida)", "ok": False, "problemas": limpeza})
    elif modo == "conferir-node-host":
        # A10-11: o node e o npm do host (setup-node) são exatamente os do tarball oficial de referência
        rel = conferir_node_host()
        for p_ in rel.get("problemas", []):
            print(f"  ✗ {p_}")
        print(f"  node do host: {rel.get('node', '?')} ({rel.get('sha256_node', '-')[:16]}), npm: {rel.get('npm_arquivos', 0)} arquivos conferidos")
    else:
        raise SystemExit(f"modo desconhecido: {modo}")
    # A15-04 (16ª etapa): etapa final com os sinais de encerramento bloqueados. Um sinal recebido em qualquer ponto
    # (inclusive um cujo SystemExit o interpretador descartou, ou um que chegou agora e está pendente) nunca vira
    # aprovação: o resultado é gravado como reprovado e o código de saída é 128 + sinal. A conferência é repetida
    # depois de gravar o resultado, logo antes da saída.
    final = modo == "isolado"
    mascara_fim = signal.pthread_sigmask(signal.SIG_BLOCK, SINAIS_ENCERRAMENTO) if final else None
    sinal = None
    try:
        estado, codigo = estado_final(rel) if modo == "isolado" else (("aprovado", 0) if rel["ok"] else ("reprovado", 1))
        rel["estado"] = estado
        sinal = sinal_recebido() if final else None
        if sinal:
            estado, codigo = interrompido(rel, sinal)
        with open(saida, "w") as f_:
            json.dump(rel, f_, ensure_ascii=False, indent=1)
        if final and not sinal:
            sinal = sinal_recebido()
            if sinal:
                estado, codigo = interrompido(rel, sinal)
                with open(saida, "w") as f_:
                    json.dump(rel, f_, ensure_ascii=False, indent=1)
        if estado == "bloqueado":
            resumos = sorted({c["resumo"] for c in rel["camadas"] if c.get("bloqueio") == "integridade"})
            print("\nRESULTADO: BLOQUEADO (integridade da 5b: não é aprovação). Para liberar, o dono revisa os arquivos acima e comenta no PR,")
            print("exatamente:  /liberar-integridade-5b <SHA completo do commit do PR> " + " ".join(resumos))
        else:
            print("\nRESULTADO:", "aprovado" if estado == "aprovado" else "REPROVADO")
    except BaseException:
        # A16-06 (17ª etapa): exceção em qualquer ponto da etapa final (montar, gravar ou imprimir o resultado) → a máscara
        # anterior volta EXATA antes de a exceção seguir, e a exceção que segue é a original: um sinal pendente é anotado
        # (SINAL_PENDENTE, nunca esquecido) em vez de levantar outro SystemExit por cima dela
        if mascara_fim is not None:
            restaurar_mascara_sem_interromper(mascara_fim)
        raise
    if mascara_fim is not None:
        # os sinais pendentes já registrados no resultado são consumidos (o código de saída fica o decidido); a máscara
        # anterior volta antes de sair (quem chamou main() no mesmo processo não herda sinais bloqueados); um sinal que
        # chegou depois da última conferência é entregue aqui e sai com 128 + sinal
        if sinal:
            while signal.sigtimedwait(SINAIS_ENCERRAMENTO, 0) is not None:
                pass
        signal.pthread_sigmask(signal.SIG_SETMASK, mascara_fim)
    sys.exit(codigo)


if __name__ == "__main__":
    main()
