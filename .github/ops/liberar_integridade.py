#!/usr/bin/env python3
"""Liberação explícita de um bloqueio de integridade da etapa 5b (só PR de pessoa). Auditorias 5 a 7 do PR #7.

A etapa 5b não consegue distinguir "um arquivo do patch mascara a regressão de outro" de "arquivos que dependem um do
outro". Num PR de pessoa o executor termina BLOQUEADO (código 3): não é aprovação e o check fica vermelho. Ele só
passa quando o dono, depois de revisar, deixa no PR um comentário exatamente assim:

    /liberar-integridade-5b <SHA completo do commit do PR> <resumo da evidência>

e a execução é repetida (re-run do job). A liberação vale para AQUELE commit e AQUELA evidência: um commit novo, ou um
problema diferente, exige outra liberação. O resumo é o hash da evidência canônica (executar_testes.evidencia_canonica:
commit testado, árvore, commit da main, hash do conteúdo efetivamente testado e, para cada problema, a classe, a causa,
o arquivo e, em falha, os testes que falharam e a contagem) — sem PIDs, horários ou pastas temporárias, então repetir
o job com a mesma evidência dá o mesmo resumo. Silêncio, ausência de comentário, comentário editado, de outra pessoa,
de bot, com texto a mais ou com SHA/resumo diferentes não liberam nada.

Conferências da execução (auditoria 7, C-N1): a evidência precisa ser DESTA execução. O commit testado (o commit de
merge da CI) precisa ter como pais o commit confiável da main e o commit do PR; árvore, commit, referência e hash do
conteúdo registrados na evidência precisam bater com o checkout atual, e o conteúdo em disco precisa ser exatamente o
do commit. Qualquer divergência, campo ausente ou valor inválido: não libera.

Quem pode liberar: os usuários donos, no CODEOWNERS do commit CONFIÁVEL da main (não o da branch), dos caminhos que
protegem este mecanismo (DONO_DE), com associação OWNER, MEMBER ou COLLABORATOR no repositório. A leitura do
CODEOWNERS segue a regra do GitHub (último padrão que casa vence; ver padrao_codeowners); um padrão que esta leitura
não suporta reprova a liberação inteira (auditoria 7, C-N3).

Erros (auditoria 7, C-N2): falha de rede, tempo esgotado, autenticação, resposta vazia, JSON malformado ou comentário
sem os campos esperados terminam com código 1 e uma mensagem, sem liberar.

Limite (docs/seguranca/protecao-estrutural.md): num PR de pessoa o próprio ci.yml vem da branch; a barreira contra um
PR que reescreva este passo é a revisão do dono (CODEOWNERS + ruleset), não este arquivo.

Uso: liberar_integridade.py <relatorio.json> [--raiz PASTA]
     ambiente: REPO (dono/nome), PR (número), HEAD_SHA (commit do PR), SHA_CONFIAVEL (main), GH_TOKEN (só leitura)
Saída: 0 liberado; 3 continua bloqueado; 1 erro ou relatório que não é um bloqueio de integridade.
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
import os
import re
import subprocess
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.append(AQUI)  # A10-04: depois da biblioteca padrão (um json.py plantado aqui não a substitui)
import executar_testes as E  # noqa: E402
if os.path.dirname(os.path.abspath(E.__file__)) != AQUI or not E.__file__.endswith(".py"):
    raise SystemExit(f"executor carregado de fora ou de bytecode: {E.__file__}")

COMANDO = re.compile(r"/liberar-integridade-5b ([0-9a-f]{40}) ([0-9a-f]{64})")   # A12-12: resumo com o sha256 inteiro
ASSOCIACOES = {"OWNER", "MEMBER", "COLLABORATOR"}
# O dono precisa ser dono destes dois caminhos (o mecanismo de liberação e os testes guardiões)
DONO_DE = (".github/ops/liberar_integridade.py", "tests/seguranca/executor_test.py")
TIMEOUT_API = 60
SHA = re.compile(r"[0-9a-f]{40}")


class Erro(Exception):
    """Falha que impede confirmar identidade, comentário ou evidência: nunca libera."""


# ------------------------------------------------------------------------------------------
# CODEOWNERS (semântica do GitHub; o que não for suportado reprova)
# ------------------------------------------------------------------------------------------
class PadraoNaoSuportado(Erro):
    pass


def padrao_codeowners(padrao):
    """Expressão regular (fullmatch no caminho relativo) de um padrão do CODEOWNERS, pela regra documentada do GitHub:
    - começa com "/" ou tem "/" no meio: relativo à raiz; senão, casa em qualquer profundidade;
    - termina com "/": a pasta e tudo dentro dela; "/**" no fim: tudo dentro;
    - "**/" no começo ou no meio: zero ou mais pastas; "*" e "?" não atravessam "/";
    - último segmento sem curinga: arquivo ou pasta (com tudo dentro); com curinga: só aquele nível (docs/* não casa
      docs/a/b).
    Não suportados pelo GitHub ou ambíguos (reprova): "!", "[", "]", "\\", "#" no padrão, "**" que não seja um segmento
    inteiro, padrão vazio."""
    if not padrao or padrao.startswith("!") or any(c in padrao for c in "[]\\#"):
        raise PadraoNaoSuportado(f"padrão do CODEOWNERS não suportado: {padrao!r}")
    ancorado = padrao.startswith("/") or "/" in padrao.rstrip("/")
    p = padrao[1:] if padrao.startswith("/") else padrao
    pasta = p.endswith("/")
    p = p.rstrip("/")
    if not p:
        raise PadraoNaoSuportado(f"padrão do CODEOWNERS vazio: {padrao!r}")
    segs = p.split("/")
    for s in segs:
        if "**" in s and s != "**":
            raise PadraoNaoSuportado(f"'**' fora de um segmento inteiro: {padrao!r}")
    out = []
    for i, s in enumerate(segs):
        ultimo = i == len(segs) - 1
        if s == "**":
            out.append(".*" if ultimo else "(?:[^/]+/)*")
            continue
        r = "".join("[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c) for c in s)
        out.append(r if ultimo else r + "/")
    corpo = "".join(out)
    if pasta:
        sufixo = "/.*"
    elif segs[-1] == "**" or any(c in segs[-1] for c in "*?"):
        sufixo = ""
    else:
        sufixo = "(?:/.*)?"
    return re.compile(("" if ancorado else "(?:.*/)?") + corpo + sufixo)


def regras_codeowners(texto):
    """[(regex, {usuários})] na ordem do arquivo. Dono que não é @usuário, @org/time ou e-mail reprova."""
    regras = []
    for n, linha in enumerate(texto.splitlines(), 1):
        t = linha.strip()
        if not t or t.startswith("#"):
            continue
        partes = t.split()
        quem = []
        for i, x in enumerate(partes[1:]):
            if x.startswith("#"):          # comentário no fim da linha
                break
            quem.append(x)
        usuarios = set()
        for q in quem:
            if re.fullmatch(r"@[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", q):
                usuarios.add(q[1:].lower())
            elif re.fullmatch(r"@[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", q) or re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", q):
                continue                    # time ou e-mail: não é um usuário que possa liberar
            else:
                raise PadraoNaoSuportado(f"CODEOWNERS linha {n}: dono não reconhecido {q!r}")
        regras.append((padrao_codeowners(partes[0]), usuarios))
    return regras


def donos_do_caminho(regras, caminho):
    """Usuários da ÚLTIMA regra que casa (regra do GitHub); nenhuma regra → ninguém."""
    achados = set()
    for rx, usuarios in regras:
        if rx.fullmatch(caminho):
            achados = usuarios
    return set(achados)


def donos(codeowners, caminhos=DONO_DE):
    """Usuários donos de TODOS os caminhos que protegem a liberação."""
    regras = regras_codeowners(codeowners)
    conjuntos = [donos_do_caminho(regras, c) for c in caminhos]
    return set.intersection(*conjuntos) if conjuntos else set()


# ------------------------------------------------------------------------------------------
# Execução real: commit testado, árvore, referência e conteúdo
# ------------------------------------------------------------------------------------------
def git(raiz, *a):
    r = subprocess.run(["git", "-c", "safe.directory=*", *a], cwd=raiz, capture_output=True, text=True)
    if r.returncode != 0:
        raise Erro(f"git {' '.join(a)} falhou")
    return r.stdout.strip()


def contexto_da_execucao(raiz, head_sha, sha_confiavel):
    """O que esta execução testou. O commit de merge da CI precisa ter como pais a main confiável e o commit do PR, e
    o conteúdo em disco precisa ser exatamente o do commit."""
    if not SHA.fullmatch(head_sha or "") or not SHA.fullmatch(sha_confiavel or ""):
        raise Erro("commit do PR ou commit confiável inválido")
    commit = git(raiz, "rev-parse", "HEAD")
    pais = git(raiz, "rev-list", "--parents", "-n", "1", "HEAD").split()[1:]
    if pais != [sha_confiavel, head_sha]:
        raise Erro("o commit testado não é o merge do commit do PR com a main confiável")
    disco, doc = E.conteudo_em_disco(raiz), E.conteudo_do_commit("HEAD", raiz)
    if doc is None or E.diferencas_conteudo(disco, doc):
        raise Erro("o conteúdo em disco difere do commit testado")
    # versão 3 da evidência (auditoria 8): o conteúdo é tudo que o commit rastreia (é o que a cópia imutável executou)
    lock = os.path.join(raiz, "package-lock.json")
    return {"commit": commit, "arvore": git(raiz, "rev-parse", "HEAD^{tree}"), "referencia": sha_confiavel,
            "conteudo": E.resumo_conteudo(doc), "lockfile": E.sha256_arquivo(lock) if os.path.isfile(lock) else "", "raiz": raiz}


# ------------------------------------------------------------------------------------------
# Decisão (pura)
# ------------------------------------------------------------------------------------------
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
    if not isinstance(ev, dict) or ev.get("etapa") != "5b" or ev.get("versao") != 4 or not isinstance(ev.get("itens"), list):
        return None, "evidência canônica ausente, de outra versão ou malformada"
    classes = [i.get("classe") if isinstance(i, dict) and isinstance(i.get("classe"), str) else None for i in ev["itens"]]
    if not isinstance(item.get("falhas", []), list) or not isinstance(item.get("inconclusivos", []), list):
        return None, "relatório com falhas/inconclusivos da 5b fora do esquema"
    # a evidência canônica precisa descrever exatamente os problemas registrados (nem mais, nem menos)
    if (not classes or classes.count("falha") != len(item.get("falhas", [])) or classes.count("inconclusivo") != len(item.get("inconclusivos", []))
            or len(classes) != len(item.get("falhas", [])) + len(item.get("inconclusivos", []))):
        return None, "evidência canônica não confere com os problemas registrados"
    esperado = E.resumo_integridade(ev)
    if item.get("resumo") != esperado:
        return None, "resumo da evidência não confere com a evidência canônica registrada"
    return item, esperado


def conferir_contexto(ev, contexto):
    """Motivo da divergência entre a evidência e a execução real, ou None."""
    if not isinstance(contexto, dict):
        return "contexto da execução ausente"
    for campo, formato in (("commit", SHA), ("arvore", SHA), ("referencia", SHA), ("conteudo", re.compile(r"[0-9a-f]{64}"))):
        valor, real = ev.get(campo), contexto.get(campo)
        if not isinstance(valor, str) or not formato.fullmatch(valor):
            return f"evidência sem {campo} válido"
        if valor != real:
            return f"{campo} da evidência não é o desta execução"
    return None


HEX64 = re.compile(r"[0-9a-f]{64}")
# A10-07: arquivos do executor que a evidência precisa citar (e que precisam ser os desta pasta, os da main)
EXECUTOR_OBRIGATORIO = ("executar_testes.py", "politica.py", "area.py", "sem_chaveiro.py", "node-referencia.json", "proc.sh")


# A12-12: esquema exato da evidência v4 (campo a mais ou a menos: recusa)
CAMPOS_EV = {"versao", "etapa", "commit", "arvore", "referencia", "conteudo", "itens", "identidade", "lockfile", "dependencias", "node",
             "python", "executor"}
CAMPOS_IDENT = {"tipo", "esperado", "base", "pais", "arvore_esperada", "patch_sha256"}
CAMPOS_NODE = {"versao", "sha256_tarball", "sha256_node", "verificado"}


def sem_chave_duplicada(pares):
    """object_pairs_hook do json: chave repetida num objeto é recusada (o json padrão ficaria com a última)."""
    d = {}
    for k, v in pares:
        if k in d:
            raise ValueError(f"chave duplicada no relatório: {k!r}")
        d[k] = v
    return d


def conferir_semantica(ev, contexto, relatorio):
    """A12-12: os campos da evidência precisam ser coerentes entre si, com o relatório da mesma execução e com o
    repositório (não basta o formato). Motivo da recusa, ou None."""
    if set(ev) != CAMPOS_EV:
        return f"evidência com campos fora do esquema v4: {sorted(set(ev) ^ CAMPOS_EV)}"
    if not isinstance(ev["identidade"], dict) or set(ev["identidade"]) != CAMPOS_IDENT:
        return "identidade da evidência fora do esquema"
    if not isinstance(ev["node"], dict) or set(ev["node"]) != CAMPOS_NODE:
        return "node da evidência fora do esquema"
    copia = relatorio.get("copia")
    if not isinstance(copia, dict):
        return "relatório sem a cópia testada (commit, árvore, dependências, node)"
    ni, di = copia.get("node_info") or {}, copia.get("dep_info") or {}
    pares = (("commit da cópia", copia.get("commit"), ev["commit"]), ("commit da cópia x commit desta execução", copia.get("commit"), contexto.get("commit")),
             ("árvore da cópia", copia.get("arvore"), ev["arvore"]), ("dependências instaladas", copia.get("dependencias"), ev["dependencias"]),
             ("lockfile instalado", di.get("lockfile_sha256"), ev["lockfile"]), ("tarball do node", ni.get("sha256_tarball"), ev["node"]["sha256_tarball"]),
             ("binário do node", ni.get("sha256_node"), ev["node"]["sha256_node"]), ("binário do node (cópia)", copia.get("node_hash"), ev["node"]["sha256_node"]),
             ("conteúdo testado", copia.get("conteudo"), ev["conteudo"]), ("python", relatorio.get("python"), ev["python"]))
    for nome, a, b in pares:
        if not isinstance(a, str) or not a or a != b:
            return f"evidência incoerente com o relatório da execução: {nome}"
    if ni.get("verificado") is not True:
        return "relatório sem o node conferido"
    try:
        refn = json.load(open(os.path.join(AQUI, "node-referencia.json"), encoding="utf-8"))
        binario = refn["sha256_binario"][E.NODE_ARQ[__import__("platform").machine()]]
    except (OSError, ValueError, KeyError, TypeError):
        return "sha256 do binário oficial do node ausente da referência da main"
    if ev["node"]["sha256_node"] != binario:
        return "binário do node da evidência diferente do binário oficial de referência"
    if not contexto.get("raiz") or not os.path.isdir(contexto["raiz"]):
        return "contexto sem o repositório para conferir os itens da evidência"
    return conferir_itens(ev, contexto, relatorio)


# A13-08 (14ª etapa): esquema FECHADO de cada item da evidência, por código. Campo a mais, a menos, de outro tipo ou com
# valor fora do permitido: recusa. "global" = o item não é de um arquivo (arquivo vazio); "arquivo" = um arquivo de
# código alterado pelo patch, que existe no commit testado.
CAUSAS_POR_ARQUIVO = {c for c, _m in E.INCONCLUSIVO}
ESQUEMA_ITENS = {
    ("inconclusivo", "comparacao_impossivel"): ({"classe", "codigo", "arquivo"}, "global"),
    ("inconclusivo", "limite_arquivos"): ({"classe", "codigo", "arquivo", "quantidade", "arquivos"}, "global"),
    ("falha", "falha_isolada"): ({"classe", "codigo", "arquivo", "testes_falhos", "contagem"}, "arquivo"),
    **{("inconclusivo", c): ({"classe", "codigo", "arquivo"}, "arquivo") for c in CAUSAS_POR_ARQUIVO},
    # a cópia imutável que mudou durante a 5b é global; a mesma causa num arquivo (execução isolada dele) é por arquivo
    ("inconclusivo", "arquivos_alterados_durante"): ({"classe", "codigo", "arquivo"}, "global|arquivo"),
}
CONTAGEM = ("tests", "pass", "fail", "cancelled")


def _caminho_ok(a):
    return isinstance(a, str) and 0 < len(a) <= 1024 and not a.startswith("/") and "\0" not in a and "\n" not in a \
        and all(p not in ("", ".", "..") for p in a.split("/"))


def alterados_pelo_git(contexto):
    """A14-03 (15ª etapa): os arquivos alterados recalculados pelo git, com a mesma regra do executor
    (arquivos_alterados com a lista da cópia imutável): todo caminho cujo blob difere entre a main confiável
    (referencia) e o commit testado — novo, alterado, apagado ou renomeado (renomear = apagar + criar) —, fora de tests/ e
    .github/. Nunca a lista que o relatório traz. None se o git não responde."""
    def arvore(sha):
        r = subprocess.run(["git", "-c", "safe.directory=*", "ls-tree", "-r", "-z", "--full-tree", sha], cwd=contexto["raiz"],
                           capture_output=True)
        if r.returncode != 0:
            return None
        out = {}
        for reg in r.stdout.split(b"\0"):
            if not reg:
                continue
            meta, _, caminho = reg.partition(b"\t")
            partes = meta.split()
            if len(partes) != 3 or not caminho:
                return None
            c = caminho.decode("utf-8", "surrogateescape")
            if not c.startswith(("tests/", ".github/")):
                out[c] = partes[2].decode()
        return out
    ref, atual = arvore(contexto.get("referencia") or ""), arvore(contexto.get("commit") or "")
    if ref is None or atual is None:
        return None
    return sorted(c for c in set(ref) | set(atual) if ref.get(c) != atual.get(c))


GLOBAIS_EXCLUSIVOS = ("comparacao_impossivel", "limite_arquivos")


def conferir_itens(ev, contexto, relatorio):
    """A13-08/A14-03: cada item no esquema do seu código e só nas combinações que o executor produz (camada_isolada),
    preso aos arquivos que o git diz que mudaram e, um a um, às linhas de falhas e inconclusivos do relatório. Motivo
    da recusa, ou None. Qualquer tipo inesperado vira recusa controlada (nunca exceção)."""
    try:
        return _conferir_itens(ev, contexto, relatorio)
    except (TypeError, ValueError, AttributeError, KeyError, IndexError) as e:
        return f"evidência malformada ({type(e).__name__}): recusada"


def _conferir_itens(ev, contexto, relatorio):
    item_5b = next((c for c in relatorio.get("camadas", []) if isinstance(c, dict) and c.get("bloqueio") == "integridade"), {})
    alterados = item_5b.get("alterados")
    if not isinstance(alterados, list) or not all(_caminho_ok(a) for a in alterados) or len(set(alterados)) != len(alterados):
        return "relatório sem a lista válida de arquivos alterados da 5b"
    falhas, inconc = item_5b.get("falhas"), item_5b.get("inconclusivos")
    if not isinstance(falhas, list) or not isinstance(inconc, list) or not all(isinstance(t, str) for t in falhas + inconc):
        return "relatório com falhas/inconclusivos da 5b fora do esquema"
    pelo_git = alterados_pelo_git(contexto)
    if pelo_git is None:
        return "não foi possível recalcular pelo git os arquivos alterados"
    if any(isinstance(i, dict) and i.get("codigo") == "comparacao_impossivel" for i in ev["itens"]):
        # o executor não conseguiu comparar, mas o liberador compara pelo git: a evidência não pode ser conferida contra os
        # arquivos realmente alterados, então nunca é liberável (fail-closed). A execução precisa ser refeita.
        return "comparacao_impossivel não é liberável: os arquivos alterados não podem ser conferidos pelo git; refaça a execução"
    if alterados != pelo_git:
        return "arquivos alterados do relatório diferentes dos recalculados pelo git (main confiável x commit testado)"
    de_codigo = [a for a in pelo_git if E.CARREGAVEL.search(a)]
    vistos, por_arquivo, globais = set(), [], []

    def existe_em(sha, a):
        return subprocess.run(["git", "-c", "safe.directory=*", "cat-file", "-e", f"{sha}:{a}"], cwd=contexto["raiz"],
                              capture_output=True).returncode == 0

    for pos, i in enumerate(ev["itens"]):
        if not isinstance(i, dict):
            return "item da evidência que não é objeto"
        if not isinstance(i.get("classe"), str) or not isinstance(i.get("codigo"), str):
            return "item da evidência com classe ou código de outro tipo"
        chave = (i["classe"], i["codigo"])
        if chave not in ESQUEMA_ITENS:
            return f"item da evidência com classe/código fora do esquema: {chave}"
        campos, alvo = ESQUEMA_ITENS[chave]
        if set(i) != campos:
            return f"item {chave[1]} com campos fora do esquema: {sorted(set(i) ^ campos)}"
        if not isinstance(i["arquivo"], str):
            return f"item {chave[1]} com campo de texto de outro tipo"
        if alvo == "global" or (alvo == "global|arquivo" and i["arquivo"] == ""):
            if i["arquivo"] != "":
                return f"item {chave[1]} é global e não pode citar arquivo"
            globais.append((pos, chave[1]))
        else:
            a = i["arquivo"]
            if not _caminho_ok(a) or not E.CARREGAVEL.search(a):
                return "item da evidência sem arquivo válido"
            if a not in de_codigo:
                return f"item da evidência cita um arquivo que o patch não alterou (pelo git): {a}"
            # A15-02 (16ª etapa): o executor também roda, sozinho, cada arquivo APAGADO pelo patch (e o nome antigo de um
            # renomeado: para o git, renomear é apagar um caminho e criar outro). O arquivo do item precisa existir no
            # commit testado OU na main confiável (apagado): os dois lados vêm do git, nunca do relatório.
            if not existe_em(contexto.get("commit"), a) and not existe_em(contexto.get("referencia"), a):
                return f"item da evidência cita um arquivo que não está no commit testado nem na main confiável: {a}"
            por_arquivo.append((pos, a, i))
        if chave == ("falha", "falha_isolada"):
            c = i["contagem"]
            if not isinstance(c, dict) or set(c) != set(CONTAGEM) or not all(type(c[k]) is int and c[k] >= 0 for k in CONTAGEM):
                return "contagem da falha isolada fora do esquema"
            if c["fail"] < 1 or c["pass"] + c["fail"] + c["cancelled"] > c["tests"]:
                return "contagem da falha isolada incoerente"
            tf = i["testes_falhos"]
            if not isinstance(tf, list) or not all(isinstance(t, str) and 0 < len(t) <= 500 for t in tf) or len(tf) > c["fail"]:
                return "testes falhos da falha isolada fora do esquema"
        if chave == ("inconclusivo", "limite_arquivos"):
            q, arqs = i["quantidade"], i["arquivos"]
            if type(q) is not int or not isinstance(arqs, list) or q != len(arqs) or q <= E.MAX_ISOLADOS:
                return "limite de arquivos incoerente"
            if arqs != de_codigo:
                return "lista de arquivos do limite diferente dos arquivos de código alterados (pelo git)"
        marca = (chave[1], i["arquivo"])
        if marca in vistos:
            return f"item repetido na evidência: {marca}"
        vistos.add(marca)
    # A15-02 (16ª etapa): ordem = a da evidência canônica do executor (evidencia_canonica ordena por chave_canonica_item,
    # o mesmo contrato): itens globais primeiro, depois os por arquivo. Antes o liberador exigia o global no fim e
    # recusava a evidência real.
    if ev["itens"] != sorted(ev["itens"], key=E.chave_canonica_item):
        return "itens da evidência fora da ordem canônica do executor"
    # combinações que camada_isolada produz (conjunto, não posição):
    #   limite_arquivos sozinho, OU itens por arquivo (no máximo um por arquivo); e, em qualquer caso, no máximo um
    #   arquivos_alterados_durante global. comparacao_impossivel já foi recusado acima.
    durante = [c for _p, c in globais if c == "arquivos_alterados_durante"]
    exclusivos = [c for _p, c in globais if c in GLOBAIS_EXCLUSIVOS]
    if len(durante) > 1:
        return "arquivos_alterados_durante global repetido"
    if len(exclusivos) > 1:
        return "comparacao_impossivel e limite_arquivos juntos na evidência"
    if exclusivos and por_arquivo:
        return f"{exclusivos[0]} combinado com itens por arquivo"
    arquivos_itens = [a for _p, a, _i in por_arquivo]
    if len(set(arquivos_itens)) != len(arquivos_itens):
        return "mais de um item para o mesmo arquivo (falha e inconclusivo juntos)"
    # cada item ↔ uma linha do relatório, na ORDEM EM QUE O EXECUTOR AS ESCREVE (camada_isolada): falhas na ordem dos
    # arquivos de código alterados; inconclusivos = o global exclusivo (limite) primeiro, os por arquivo na ordem dos
    # arquivos, e o arquivos_alterados_durante global por último
    ordem = {a: n for n, a in enumerate(de_codigo)}
    pos = lambda i: ordem.get(i["arquivo"], -1)
    seq_falhas = sorted((i for i in ev["itens"] if i["classe"] == "falha"), key=pos)
    seq_inc = ([i for i in ev["itens"] if i["classe"] == "inconclusivo" and i["codigo"] in GLOBAIS_EXCLUSIVOS]
               + sorted((i for i in ev["itens"] if i["classe"] == "inconclusivo" and i["arquivo"] != ""), key=pos)
               + [i for i in ev["itens"] if i["classe"] == "inconclusivo" and i["arquivo"] == "" and i["codigo"] not in GLOBAIS_EXCLUSIVOS])
    if len(seq_falhas) != len(falhas) or len(seq_inc) != len(inconc):
        return "evidência com número de itens diferente das linhas de falhas/inconclusivos do relatório"
    for i, texto in list(zip(seq_falhas, falhas)) + list(zip(seq_inc, inconc)):
        cod, a = i["codigo"], i["arquivo"]
        if cod == "falha_isolada":
            ok = texto.startswith(f"{a}: sozinho sobre a main, não passa nos testes confiáveis")
        elif cod == "comparacao_impossivel":
            ok = texto == "não foi possível comparar o patch com o commit confiável"
        elif cod == "limite_arquivos":
            ok = texto == f"{i['quantidade']} arquivos alterados (máximo {E.MAX_ISOLADOS}): execução isolada não realizada"
        elif a == "":
            ok = texto == "a cópia imutável mudou durante a execução isolada"
        else:
            ok = texto.startswith(f"{a}: a execução isolada não terminou de forma confiável: ")
        if not ok:
            return f"item {cod} não corresponde à linha do relatório na mesma posição"
    return None


def conferir_v4(ev, contexto, head_sha, relatorio):
    """Auditoria 10 (A10-07): os campos da versão 4 são obrigatórios e precisam ser coerentes com ESTA execução.
    Motivo da recusa, ou None. Campo ausente, nulo, de outro tipo ou de outro valor: recusa."""
    ident = ev.get("identidade")
    if not isinstance(ident, dict):
        return "evidência sem identidade do objeto testado"
    ref = contexto.get("referencia")
    for campo, esperado in (("tipo", "pr"), ("esperado", head_sha), ("base", ref), ("arvore_esperada", contexto.get("arvore")), ("patch_sha256", "")):
        if not isinstance(ident.get(campo), str) or ident.get(campo) != esperado:
            return f"identidade da evidência: {campo} ausente ou diferente desta execução"
    if not isinstance(ident.get("pais"), list) or ident["pais"] != [ref, head_sha]:
        return "identidade da evidência: pais diferentes de [main confiável, commit do PR]"
    for campo in ("lockfile", "dependencias", "executor"):
        if not isinstance(ev.get(campo), str) or not HEX64.fullmatch(ev[campo]):
            return f"evidência sem {campo} válido"
    if ev["lockfile"] != contexto.get("lockfile"):
        return "lockfile da evidência não é o desta execução"
    node = ev.get("node")
    if not isinstance(node, dict):
        return "evidência sem o node"
    if node.get("verificado") is not True:
        return "node da evidência NÃO verificado (só vale com o tarball oficial conferido)"
    try:
        refn = json.load(open(os.path.join(AQUI, "node-referencia.json"), encoding="utf-8"))
        fixado = refn["sha256"][E.NODE_ARQ[__import__("platform").machine()]]
    except (OSError, ValueError, KeyError, TypeError):
        return "node de referência da main indisponível para conferir a evidência"
    if node.get("versao") != refn.get("versao") or node.get("sha256_tarball") != fixado:
        return "node da evidência diferente do node de referência da main"
    if not isinstance(node.get("sha256_node"), str) or not HEX64.fullmatch(node["sha256_node"]):
        return "evidência sem o sha256 do binário do node"
    if not isinstance(ev.get("python"), str) or ev["python"] != sys.version.split()[0]:
        return "python da evidência diferente do desta execução"
    execu = relatorio.get("executor")
    if not isinstance(execu, dict) or E.hashlib.sha256(json.dumps(execu, sort_keys=True).encode()).hexdigest() != ev["executor"]:
        return "executor da evidência não confere com o relatório"
    if any(f not in execu for f in EXECUTOR_OBRIGATORIO):
        return "executor da evidência incompleto"
    for nome, h in execu.items():
        caminho = os.path.join(AQUI, nome)
        if not isinstance(nome, str) or "/" in nome or not isinstance(h, str) or not os.path.isfile(caminho) or E.sha256_arquivo(caminho) != h:
            return f"executor da evidência diferente do executor da main ({nome})"
    return None


def decidir(relatorio, comentarios, donos_validos, head_sha, contexto):
    """(liberado, explicação). Pura: relatório, comentários (formato da API do GitHub), donos, commit do PR e o
    contexto real da execução (contexto_da_execucao)."""
    if not SHA.fullmatch(head_sha or ""):
        return False, "commit do PR inválido"
    item, resumo = bloqueio(relatorio)
    if item is None:
        return False, resumo
    divergencia = (conferir_contexto(item["evidencia"], contexto) or conferir_v4(item["evidencia"], contexto, head_sha, relatorio)
                   or conferir_semantica(item["evidencia"], contexto, relatorio))
    if divergencia:
        return False, divergencia
    if not donos_validos:
        return False, "nenhum usuário pode liberar (CODEOWNERS)"
    for c in comentarios:
        u = c["user"]
        m = COMANDO.fullmatch((c["body"] or "").strip())
        if not m:
            continue
        quem = u["login"].lower()
        if (u["type"] == "User" and quem in donos_validos and c["author_association"] in ASSOCIACOES
                and c["created_at"] and c["created_at"] == c["updated_at"]
                and m.group(1) == head_sha and m.group(2) == resumo):
            return True, f"liberado por @{quem} ({c.get('html_url') or 'comentário'}) para o commit {head_sha[:12]} e a evidência {resumo}"
    return False, (f"nenhuma liberação válida: o dono precisa comentar exatamente "
                   f"'/liberar-integridade-5b {head_sha} {resumo}' e repetir a execução")


# ------------------------------------------------------------------------------------------
# API do GitHub
# ------------------------------------------------------------------------------------------
def validar_comentarios(paginas):
    """Lista de comentários com todos os campos exigidos, ou Erro (resposta vazia, incompleta ou inesperada)."""
    if not isinstance(paginas, list):
        raise Erro("resposta da API inesperada (não é uma lista de páginas)")
    out = []
    for p in paginas:
        for c in (p if isinstance(p, list) else [p]):
            if not isinstance(c, dict):
                raise Erro("resposta da API inesperada (comentário não é um objeto)")
            u = c.get("user")
            if (not isinstance(u, dict) or not isinstance(u.get("login"), str) or not isinstance(u.get("type"), str)
                    or not isinstance(c.get("author_association"), str) or not isinstance(c.get("created_at"), str)
                    or not isinstance(c.get("updated_at"), str) or not isinstance(c.get("body"), (str, type(None)))):
                raise Erro("resposta da API incompleta (comentário sem autor, associação, datas ou texto)")
            out.append(c)
    return out


def buscar_comentarios(repo, pr):
    try:
        api = subprocess.run(["gh", "api", "--paginate", "--slurp", f"repos/{repo}/issues/{pr}/comments?per_page=100"],
                             capture_output=True, text=True, timeout=TIMEOUT_API)
    except subprocess.TimeoutExpired:
        raise Erro(f"a API do GitHub não respondeu em {TIMEOUT_API}s")
    except OSError as e:
        raise Erro(f"não foi possível chamar a API do GitHub ({e.strerror or e})")
    if api.returncode != 0:
        detalhe = E.uma_linha(api.stderr.strip())[:200]
        raise Erro(f"a API do GitHub recusou ou falhou (código {api.returncode}): {detalhe}")
    if not api.stdout.strip():
        raise Erro("a API do GitHub devolveu uma resposta vazia")
    try:
        paginas = json.loads(api.stdout)
    except ValueError as e:
        raise Erro(f"a API do GitHub devolveu JSON malformado ({e.msg} na posição {e.pos})")
    return validar_comentarios(paginas)


def executar(argv):
    args = [a for a in argv if a != "--raiz"]
    raiz = E.ROOT
    if "--raiz" in argv:
        i = argv.index("--raiz")
        if i + 1 >= len(argv):
            raise Erro("--raiz sem pasta")
        raiz = os.path.realpath(argv[i + 1])
        args = argv[:i] + argv[i + 2:]
    if len(args) != 1:
        raise Erro("uso: liberar_integridade.py <relatorio.json> [--raiz PASTA]")
    try:
        relatorio = json.load(open(args[0], encoding="utf-8"), object_pairs_hook=sem_chave_duplicada)
    except (OSError, ValueError) as e:
        raise Erro("relatório ilegível (" + ("chave duplicada" if "chave duplicada" in str(e) else type(e).__name__) + ")")
    if not isinstance(relatorio, dict) or not isinstance(relatorio.get("camadas"), list):
        raise Erro("relatório malformado")
    repo, pr, head, confiavel = (os.environ.get(k, "") for k in ("REPO", "PR", "HEAD_SHA", "SHA_CONFIAVEL"))
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not pr.isdigit() or not SHA.fullmatch(confiavel) or not SHA.fullmatch(head):
        raise Erro("REPO, PR, HEAD_SHA ou SHA_CONFIAVEL inválidos")
    contexto = contexto_da_execucao(raiz, head, confiavel)
    co = subprocess.run(["git", "-c", "safe.directory=*", "show", f"{confiavel}:.github/CODEOWNERS"], cwd=raiz, capture_output=True, text=True)
    if co.returncode != 0:
        raise Erro("CODEOWNERS ausente no commit confiável")
    validos = donos(co.stdout)
    if not validos:
        raise Erro("o CODEOWNERS da main não define um usuário dono de " + " e ".join(DONO_DE))
    liberado, explicacao = decidir(relatorio, buscar_comentarios(repo, pr), validos, head, contexto)
    print(("LIBERADO: " if liberado else "CONTINUA BLOQUEADO: ") + E.uma_linha(explicacao))
    return 0 if liberado else 3


def main():
    try:
        return executar(sys.argv[1:])
    except Erro as e:
        print(f"::error::liberação não confirmada: {E.uma_linha(str(e))}")
        return 1
    except Exception as e:  # inesperado: falha fechada, com o tipo do erro para diagnóstico e sem traceback
        print(f"::error::liberação não confirmada (erro inesperado {type(e).__name__}): {E.uma_linha(str(e))[:200]}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
